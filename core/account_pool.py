"""
Quản lý kho tài khoản Mail / Phone (đọc từ file .txt, rút dòng an toàn đa luồng)
và lưu kết quả đăng ký tài khoản ra CSV + SQLite.
"""

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import csv
import os
from pathlib import Path
import sqlite3
import threading
from typing import Callable, Dict, Generic, List, Optional, TypeVar

from config import (
    ACCOUNTS_CSV_FILE,
    ACCOUNTS_DB_FILE,
    DATA_DIR,
    DEVICES_CONFIG_FILE,
    MAIL_POOL_FILE,
    PHONE_POOL_FILE,
    RESET_CONFIG,
    RESULTS_DIR,
)

T = TypeVar("T")


@dataclass(frozen=True)
class MailAccount:
    email: str
    password: str
    refresh_token: str
    client_id: str
    raw_line: str

    @property
    def username(self) -> str:
        return self.email.split("@", 1)[0]


@dataclass(frozen=True)
class PhoneAccount:
    sdt: str
    sms_url: str
    raw_line: str


@dataclass(frozen=True)
class DeviceResetSpec:
    serial: str
    changer_tool: str = ""
    sock: str = ""
    change_ip_link: str = ""


def parse_mail_line(line: str) -> Optional[MailAccount]:
    raw = (line or "").strip()
    if not raw or raw.startswith("#"):
        return None
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 4 or not all(parts[:4]):
        return None
    core_parts = parts[:4]
    return MailAccount(
        email=core_parts[0],
        password=core_parts[1],
        refresh_token=core_parts[2],
        client_id=core_parts[3],
        raw_line="|".join(core_parts),
    )


def normalize_mail_line(line: str) -> str:
    """Chuẩn hóa dòng mail (bỏ mail khôi phục ở cuối nếu có, giữ 4 phần đầu)."""
    acc = parse_mail_line(line)
    return acc.raw_line if acc is not None else (line or "").strip()


def parse_phone_line(line: str) -> Optional[PhoneAccount]:
    raw = (line or "").strip()
    if not raw or raw.startswith("#"):
        return None
    parts = [p.strip() for p in raw.split("|", 1)]
    if len(parts) != 2 or not all(parts):
        return None
    return PhoneAccount(sdt=parts[0], sms_url=parts[1], raw_line=f"{parts[0]}|{parts[1]}")


def ensure_data_files_exist() -> None:
    """Tạo sẵn thư mục data/ và các tệp mails.txt, phones.txt rỗng nếu chưa có."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for path in (MAIL_POOL_FILE, PHONE_POOL_FILE):
        if not path.exists():
            path.write_text("", encoding="utf-8")


def load_device_reset_configs(path: Path = DEVICES_CONFIG_FILE) -> Dict[str, DeviceResetSpec]:
    """Đọc cấu hình riêng từng thiết bị từ data/devices.txt (serial|changer|sock|change_ip_link)."""
    specs: Dict[str, DeviceResetSpec] = {}
    if not path.is_file():
        return specs
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        parts = [p.strip() for p in raw.split("|")]
        if not parts[0]:
            continue
        serial = parts[0]
        changer = parts[1] if len(parts) > 1 and parts[1] else RESET_CONFIG["changer_tool"]
        sock = parts[2] if len(parts) > 2 else ""
        ip_link = parts[3] if len(parts) > 3 else ""
        specs[serial] = DeviceResetSpec(
            serial=serial,
            changer_tool=changer,
            sock=sock,
            change_ip_link=ip_link,
        )
    return specs


class FileAccountPool(Generic[T]):
    """
    Hàng đợi đọc từ tệp .txt an toàn đa luồng.
    Mỗi lần acquire() rút 1 dòng ở đầu và ghi lại phần còn lại xuống đĩa ngay lập tức.
    Hỗ trợ restore() để hoàn trả tài khoản chưa dùng (ví dụ SĐT dự phòng không bị hỏi SMS).
    """

    def __init__(
        self,
        file_path: Path,
        parser: Callable[[str], Optional[T]],
        formatter: Callable[[T], str],
    ) -> None:
        self.file_path = Path(file_path)
        self._parser = parser
        self._formatter = formatter
        self._lock = threading.Lock()
        self._items: List[T] = []
        self._comments: List[str] = []
        self.reload()

    def reload(self) -> int:
        with self._lock:
            self._items = []
            self._comments = []
            seen = set()
            if self.file_path.is_file():
                text = self.file_path.read_text(encoding="utf-8-sig", errors="replace")
                for line in text.splitlines():
                    stripped = line.strip()
                    if stripped.startswith("#"):
                        self._comments.append(stripped)
                        continue
                    parsed = self._parser(stripped)
                    if parsed is None:
                        continue
                    key = self._formatter(parsed)
                    if key not in seen:
                        seen.add(key)
                        self._items.append(parsed)
            return len(self._items)

    def _flush_locked(self) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        lines = list(self._comments) + [self._formatter(item) for item in self._items]
        content = ("\n".join(lines) + "\n") if lines else ""
        tmp = self.file_path.with_name(f"{self.file_path.name}.{os.getpid()}.tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, self.file_path)

    def acquire(self) -> Optional[T]:
        with self._lock:
            if not self._items:
                return None
            item = self._items.pop(0)
            self._flush_locked()
            return item

    def restore(self, item: Optional[T], *, front: bool = True) -> None:
        if item is None:
            return
        with self._lock:
            key = self._formatter(item)
            if any(self._formatter(existing) == key for existing in self._items):
                return
            if front:
                self._items.insert(0, item)
            else:
                self._items.append(item)
            self._flush_locked()

    def remaining(self) -> int:
        with self._lock:
            return len(self._items)


def create_mail_pool(path: Path = MAIL_POOL_FILE) -> FileAccountPool[MailAccount]:
    return FileAccountPool(path, parse_mail_line, lambda item: item.raw_line)


def create_phone_pool(path: Path = PHONE_POOL_FILE) -> FileAccountPool[PhoneAccount]:
    return FileAccountPool(path, parse_phone_line, lambda item: item.raw_line)


CSV_HEADERS = [
    "sdt",
    "email",
    "password",
    "link",
    "isMailAdded",
    "accountCreated",
    "status",
    "device_id",
    "note",
    "created_at",
]


class AccountResultStore:
    """Lưu kết quả reg acc an toàn đa luồng vào cả CSV và SQLite."""

    def __init__(
        self,
        csv_path: Path = ACCOUNTS_CSV_FILE,
        db_path: Path = ACCOUNTS_DB_FILE,
    ) -> None:
        self.csv_path = Path(csv_path)
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._init_storage()

    def _init_storage(self) -> None:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if not self.csv_path.exists() or self.csv_path.stat().st_size == 0:
                with self.csv_path.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow(CSV_HEADERS)
            with closing(sqlite3.connect(str(self.db_path))) as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS execution_records (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        sdt TEXT NOT NULL DEFAULT '',
                        email TEXT NOT NULL DEFAULT '',
                        password TEXT NOT NULL DEFAULT '',
                        link TEXT NOT NULL DEFAULT '',
                        isMailAdded TEXT NOT NULL DEFAULT 'false',
                        accountCreated TEXT NOT NULL DEFAULT 'false',
                        status TEXT NOT NULL DEFAULT 'fail',
                        device_id TEXT NOT NULL DEFAULT '',
                        note TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                conn.commit()

    def save(
        self,
        *,
        sdt: str = "",
        email: str = "",
        password: str = "",
        link: str = "",
        is_mail_added: bool = False,
        account_created: bool = False,
        status: str = "fail",
        device_id: str = "",
        note: str = "",
    ) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mail_flag = "true" if is_mail_added else "false"
        created_flag = "true" if account_created else "false"
        norm_status = "success" if str(status).lower() in ("success", "ok", "true") else "fail"
        row = [
            sdt,
            email,
            password,
            link,
            mail_flag,
            created_flag,
            norm_status,
            device_id,
            note,
            ts,
        ]
        with self._lock:
            with self.csv_path.open("a", encoding="utf-8-sig", newline="") as f:
                csv.writer(f).writerow(row)
            with closing(sqlite3.connect(str(self.db_path))) as conn:
                conn.execute(
                    """
                    INSERT INTO execution_records
                        (sdt, email, password, link, isMailAdded, accountCreated, status, device_id, note, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    tuple(row),
                )
                conn.commit()
