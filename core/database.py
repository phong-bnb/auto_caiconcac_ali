"""
Quản lý cơ sở dữ liệu SQLite cho hệ thống eBay Phone Automation:
1. Bảng `ebay_accounts`: Lưu và quản lý hồ sơ 20 tài khoản eBay gắn theo từng máy
   (serial, device_name, ebay_username, email, phone, password, changer_tool,
    browser_package, proxy, change_ip_link, account_status, total_sessions, last_run_at, notes).
2. Bảng `session_history`: Lưu nhật ký từng phiên chạy & hàng đợi xử lý
   (serial, device_name, mode, email, phone, keyword_or_link, products_viewed,
    watchlist_added, cart_added, captcha_hit, public_ip, country, status, notes, created_at).
"""

import csv
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple


ACCOUNT_COLUMNS: Tuple[Tuple[str, str, str], ...] = (
    ("serial", "Serial Máy", "text"),
    ("device_name", "Tên Máy", "text"),
    ("ebay_username", "User eBay", "text"),
    ("email", "Email", "text"),
    ("phone", "SĐT", "text"),
    ("password", "Mật Khẩu", "text"),
    ("changer_tool", "Changer", "text"),
    ("browser_package", "Browser", "text"),
    ("proxy", "Proxy", "text"),
    ("change_ip_link", "Link Đổi IP", "text"),
    ("account_status", "Trạng Thái Acc", "status"),
    ("total_sessions", "Số Phiên", "int"),
    ("last_run_at", "Chạy Gần Nhất", "datetime"),
    ("notes", "Ghi Chú", "text"),
    ("updated_at", "Cập Nhật", "datetime"),
)

HISTORY_COLUMNS: Tuple[Tuple[str, str, str], ...] = (
    ("serial", "Serial Máy", "text"),
    ("device_name", "Tên Máy", "text"),
    ("mode", "Chế Độ", "text"),
    ("email", "Email", "text"),
    ("phone", "SĐT", "text"),
    ("keyword_or_link", "Từ Khóa / Link", "text"),
    ("products_viewed", "Đã Xem (SP)", "int"),
    ("watchlist_added", "Watchlist", "int"),
    ("cart_added", "Add Cart", "int"),
    ("captcha_hit", "Captcha", "bool"),
    ("public_ip", "IP Public", "text"),
    ("country", "Quốc Gia", "text"),
    ("status", "Trạng Thái", "status"),
    ("notes", "Ghi Chú", "text"),
    ("created_at", "Thời Gian", "datetime"),
)

EXECUTION_RECORD_COLUMNS: Tuple[Tuple[str, str, str], ...] = (
    ("sdt", "SĐT", "text"),
    ("email", "Email", "text"),
    ("password", "Mật Khẩu", "text"),
    ("link", "Link", "text"),
    ("isMailAdded", "isMailAdded", "bool"),
    ("accountCreated", "accountCreated", "bool"),
    ("status", "Trạng Thái", "status"),
    ("created_at", "Thời Gian Ghi", "datetime"),
)


def normalize_bool_str(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    s = str(val or "").strip().lower()
    return "true" if s in ("true", "1", "yes", "y", "x", "on") else "false"


def normalize_status(raw_status: Any, allowed: Tuple[str, ...], default: str) -> str:
    s = str(raw_status or "").strip().lower()
    if s in allowed:
        return s
    return default


class _BaseTableStore:
    """Lớp nền chung cho thao tác bảng SQLite an toàn đa luồng."""

    def __init__(
        self,
        db_path: Path,
        table_name: str,
        columns: Tuple[Tuple[str, str, str], ...],
        unique_keys: Tuple[str, ...],
        default_sort_col: str,
        lock: threading.Lock,
    ):
        self.db_path = Path(db_path)
        self.table_name = table_name
        self.columns = columns
        self.col_keys = tuple(c[0] for c in columns)
        self.col_labels = {c[0]: c[1] for c in columns}
        self.col_types = {c[0]: c[2] for c in columns}
        self.unique_keys = unique_keys
        self.default_sort_col = default_sort_col
        self._lock = lock
        self._init_table()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _default_sql_literal(self, col_type: str) -> str:
        if col_type == "bool":
            return "'false'"
        if col_type == "int":
            return "'0'"
        return "''"

    def _normalize_value(self, key: str, val: Any, for_insert: bool = False) -> str:
        ctype = self.col_types.get(key, "text")
        if ctype == "bool":
            return normalize_bool_str(val)
        if ctype == "int":
            try:
                return str(int(str(val).strip() or "0"))
            except ValueError:
                return "0"
        if ctype == "datetime":
            s = str(val or "").strip()
            if for_insert and not s:
                return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return s
        return str(val or "").strip()

    def _init_table(self) -> None:
        cols_sql = ", ".join(
            f'"{k}" TEXT NOT NULL DEFAULT {self._default_sql_literal(t)}'
            for k, _, t in self.columns
        )
        with self._lock:
            with self._connect() as conn:
                conn.execute(f'CREATE TABLE IF NOT EXISTS "{self.table_name}" ({cols_sql})')
                existing = {
                    row["name"]
                    for row in conn.execute(f'PRAGMA table_info("{self.table_name}")').fetchall()
                }
                for key, _, ctype in self.columns:
                    if key not in existing:
                        conn.execute(
                            f'ALTER TABLE "{self.table_name}" ADD COLUMN "{key}" '
                            f'TEXT NOT NULL DEFAULT {self._default_sql_literal(ctype)}'
                        )
                conn.commit()

    def insert_record(self, data: Optional[Dict[str, Any]] = None, **kwargs: Any) -> int:
        merged: Dict[str, Any] = {}
        if data:
            merged.update(data)
        merged.update(kwargs)
        values = tuple(self._normalize_value(k, merged.get(k, ""), for_insert=True) for k in self.col_keys)
        cols_part = ", ".join(f'"{k}"' for k in self.col_keys)
        q_part = ", ".join("?" for _ in self.col_keys)
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    f'INSERT INTO "{self.table_name}" ({cols_part}) VALUES ({q_part})',
                    values,
                )
                conn.commit()
                return int(cur.lastrowid or 0)

    def update_record(
        self,
        rowid: Optional[int] = None,
        where: Optional[Dict[str, Any]] = None,
        upsert: bool = False,
        **fields: Any,
    ) -> bool:
        clean_fields = {
            k: self._normalize_value(k, v, for_insert=False)
            for k, v in fields.items()
            if k in self.col_types and v is not None
        }
        with self._lock:
            with self._connect() as conn:
                target_rowid = rowid
                if target_rowid is None and where:
                    cond_parts = []
                    cond_vals = []
                    for wk, wv in where.items():
                        if wk in self.col_types:
                            cond_parts.append(f'"{wk}" = ?')
                            cond_vals.append(self._normalize_value(wk, wv))
                    if cond_parts:
                        row = conn.execute(
                            f'SELECT rowid FROM "{self.table_name}" WHERE {" AND ".join(cond_parts)} '
                            f'ORDER BY rowid DESC LIMIT 1',
                            tuple(cond_vals),
                        ).fetchone()
                        if row is not None:
                            target_rowid = int(row["rowid"])
                if target_rowid is None:
                    if not upsert:
                        return False
                    merged = dict(where or {})
                    merged.update(clean_fields)
                    vals = tuple(self._normalize_value(k, merged.get(k, ""), for_insert=True) for k in self.col_keys)
                    cols_part = ", ".join(f'"{k}"' for k in self.col_keys)
                    q_part = ", ".join("?" for _ in self.col_keys)
                    conn.execute(
                        f'INSERT INTO "{self.table_name}" ({cols_part}) VALUES ({q_part})',
                        vals,
                    )
                    conn.commit()
                    return True
                if not clean_fields:
                    return False
                set_sql = ", ".join(f'"{k}" = ?' for k in clean_fields)
                params = list(clean_fields.values()) + [int(target_rowid)]
                cur = conn.execute(
                    f'UPDATE "{self.table_name}" SET {set_sql} WHERE rowid = ?',
                    tuple(params),
                )
                conn.commit()
                return (cur.rowcount or 0) > 0

    def update_records_by_rowids(self, rowids: Iterable[int], **fields: Any) -> int:
        ids = [int(r) for r in rowids]
        clean_fields = {
            k: self._normalize_value(k, v, for_insert=False)
            for k, v in fields.items()
            if k in self.col_types and v is not None
        }
        if not ids or not clean_fields:
            return 0
        set_sql = ", ".join(f'"{k}" = ?' for k in clean_fields)
        q_ids = ",".join("?" for _ in ids)
        params = list(clean_fields.values()) + ids
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    f'UPDATE "{self.table_name}" SET {set_sql} WHERE rowid IN ({q_ids})',
                    tuple(params),
                )
                conn.commit()
                return int(cur.rowcount or 0)

    def delete_records_by_rowids(self, rowids: Iterable[int]) -> int:
        ids = [int(r) for r in rowids]
        if not ids:
            return 0
        q_ids = ",".join("?" for _ in ids)
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    f'DELETE FROM "{self.table_name}" WHERE rowid IN ({q_ids})',
                    tuple(ids),
                )
                conn.commit()
                return int(cur.rowcount or 0)

    def fetch_records_with_rowid(
        self,
        keyword: str = "",
        sort_by: Optional[str] = None,
        sort_desc: bool = True,
        status_filter: str = "",
        status_col: str = "status",
    ) -> List[Tuple[Any, ...]]:
        col = sort_by if sort_by in self.col_types else self.default_sort_col
        order_dir = "DESC" if sort_desc else "ASC"
        if self.col_types.get(col) == "int":
            order_expr = f'CAST("{col}" AS INTEGER) {order_dir}'
        elif self.col_types.get(col) == "datetime":
            order_expr = f'"{col}" {order_dir}'
        else:
            order_expr = f'"{col}" COLLATE NOCASE {order_dir}'

        where_parts: List[str] = []
        params: List[Any] = []
        kw = (keyword or "").strip()
        if kw:
            like = f"%{kw}%"
            or_sql = " OR ".join(f'"{k}" LIKE ?' for k in self.col_keys)
            where_parts.append(f"({or_sql})")
            params.extend([like] * len(self.col_keys))

        st = (status_filter or "").strip().lower()
        if st and st != "tất cả" and status_col in self.col_types:
            where_parts.append(f'LOWER("{status_col}") = ?')
            params.append(st)

        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        cols_sql = ", ".join(f'"{k}"' for k in self.col_keys)
        sql = (
            f'SELECT rowid, {cols_sql} FROM "{self.table_name}" '
            f'{where_sql} ORDER BY {order_expr}, rowid {order_dir}'
        )
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(sql, tuple(params)).fetchall()
                return [tuple(row[i] for i in range(len(self.col_keys) + 1)) for row in rows]

    def fetch_records(
        self,
        keyword: str = "",
        sort_by: Optional[str] = None,
        sort_desc: bool = True,
        status_filter: str = "",
        status_col: str = "status",
    ) -> List[Tuple[Any, ...]]:
        return [
            r[1:]
            for r in self.fetch_records_with_rowid(
                keyword=keyword,
                sort_by=sort_by,
                sort_desc=sort_desc,
                status_filter=status_filter,
                status_col=status_col,
            )
        ]

    def _collect_duplicate_rowids(self, rows: List[sqlite3.Row]) -> Tuple[List[int], int]:
        groups: Dict[Tuple[str, ...], List[sqlite3.Row]] = {}
        for r in rows:
            key_vals = tuple(str(r[k] or "").strip().casefold() for k in self.unique_keys)
            if not any(key_vals):
                continue
            groups.setdefault(key_vals, []).append(r)
        to_delete: List[int] = []
        dup_groups = 0
        for grp in groups.values():
            if len(grp) <= 1:
                continue
            dup_groups += 1
            # Giữ dòng mới nhất (rowid lớn nhất) hoặc có status='active'/'success'
            best = max(
                grp,
                key=lambda r: (
                    1 if str(r[self.col_keys[-1]] or "") else 0,
                    int(r["rowid"]),
                ),
            )
            best_id = int(best["rowid"])
            for r in grp:
                rid = int(r["rowid"])
                if rid != best_id:
                    to_delete.append(rid)
        return to_delete, dup_groups

    def count_duplicate_records(self) -> Tuple[int, int]:
        cols_sql = ", ".join(f'"{k}"' for k in self.col_keys)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(f'SELECT rowid, {cols_sql} FROM "{self.table_name}"').fetchall()
                del_ids, groups = self._collect_duplicate_rowids(rows)
                return len(del_ids), groups

    def delete_duplicate_records(self) -> int:
        cols_sql = ", ".join(f'"{k}"' for k in self.col_keys)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(f'SELECT rowid, {cols_sql} FROM "{self.table_name}"').fetchall()
                del_ids, _ = self._collect_duplicate_rowids(rows)
                if not del_ids:
                    return 0
                deleted = 0
                for i in range(0, len(del_ids), 500):
                    chunk = del_ids[i : i + 500]
                    q = ",".join("?" for _ in chunk)
                    cur = conn.execute(f'DELETE FROM "{self.table_name}" WHERE rowid IN ({q})', tuple(chunk))
                    deleted += int(cur.rowcount or 0)
                conn.commit()
                return deleted

    def clear_all(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(f'DELETE FROM "{self.table_name}"')
                conn.commit()

    def export_csv(
        self,
        file_path: str,
        keyword: str = "",
        sort_by: Optional[str] = None,
        sort_desc: bool = True,
        status_filter: str = "",
        status_col: str = "status",
    ) -> int:
        rows = self.fetch_records(
            keyword=keyword,
            sort_by=sort_by,
            sort_desc=sort_desc,
            status_filter=status_filter,
            status_col=status_col,
        )
        with open(file_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(list(self.col_keys))
            writer.writerows(rows)
        return len(rows)


class EbayDatabase:
    """
    Database SQLite tổng hợp gồm 2 bảng:
    - `accounts` (`ebay_accounts`): Hồ sơ 20 acc eBay theo từng máy
    - `history` (`session_history`): Lịch sử từng phiên chạy & quản lý Mail/SĐT/Link
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self.accounts = _BaseTableStore(
            db_path=self.db_path,
            table_name="ebay_accounts",
            columns=ACCOUNT_COLUMNS,
            unique_keys=("serial",),
            default_sort_col="updated_at",
            lock=self._lock,
        )
        self.history = _BaseTableStore(
            db_path=self.db_path,
            table_name="session_history",
            columns=HISTORY_COLUMNS,
            unique_keys=("serial", "keyword_or_link", "created_at"),
            default_sort_col="created_at",
            lock=self._lock,
        )
        self.registrations = _BaseTableStore(
            db_path=self.db_path,
            table_name="execution_records",
            columns=EXECUTION_RECORD_COLUMNS,
            unique_keys=("email", "sdt", "created_at"),
            default_sort_col="created_at",
            lock=self._lock,
        )

    def upsert_account_for_device(self, serial: str, **fields: Any) -> bool:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        fields.setdefault("updated_at", now_str)
        return self.accounts.update_record(
            where={"serial": serial},
            upsert=True,
            serial=serial,
            **fields,
        )

    def get_account_by_serial(self, serial: str) -> Optional[Dict[str, str]]:
        with self._lock:
            with self.accounts._connect() as conn:
                row = conn.execute(
                    'SELECT * FROM "ebay_accounts" WHERE "serial" = ? ORDER BY rowid DESC LIMIT 1',
                    (str(serial).strip(),),
                ).fetchone()
                if row is None:
                    return None
                return {k: str(row[k]) for k in self.accounts.col_keys}

    def bump_account_session(self, serial: str, status: Optional[str] = None) -> None:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        acc = self.get_account_by_serial(serial)
        count = 0
        if acc:
            try:
                count = int(acc.get("total_sessions") or "0")
            except ValueError:
                count = 0
        updates: Dict[str, Any] = {
            "total_sessions": str(count + 1),
            "last_run_at": now_str,
            "updated_at": now_str,
        }
        if status:
            updates["account_status"] = status
        self.accounts.update_record(where={"serial": serial}, upsert=True, serial=serial, **updates)

    def log_session(
        self,
        serial: str,
        device_name: str = "",
        mode: str = "organic_keyword",
        email: str = "",
        phone: str = "",
        keyword_or_link: str = "",
        products_viewed: int = 0,
        watchlist_added: int = 0,
        cart_added: int = 0,
        captcha_hit: bool = False,
        public_ip: str = "",
        country: str = "",
        status: str = "success",
        notes: str = "",
    ) -> int:
        return self.history.insert_record(
            serial=serial,
            device_name=device_name,
            mode=mode,
            email=email,
            phone=phone,
            keyword_or_link=keyword_or_link,
            products_viewed=products_viewed,
            watchlist_added=watchlist_added,
            cart_added=cart_added,
            captcha_hit=captcha_hit,
            public_ip=public_ip,
            country=country,
            status=normalize_status(status, ("success", "fail", "captcha", "stopped"), "success"),
            notes=notes,
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )

    def fetch_failed_history_items(self) -> List[Dict[str, str]]:
        rows = self.history.fetch_records(status_filter="fail")
        keys = self.history.col_keys
        return [dict(zip(keys, r)) for r in rows]

    def log_registration(
        self,
        *,
        sdt: str = "",
        email: str = "",
        password: str = "",
        link: str = "",
        is_mail_added: bool = False,
        account_created: bool = False,
        status: str = "fail",
    ) -> int:
        return self.registrations.insert_record(
            sdt=sdt,
            email=email,
            password=password,
            link=link,
            isMailAdded=is_mail_added,
            accountCreated=account_created,
            status=normalize_status(status, ("success", "fail"), "fail"),
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
