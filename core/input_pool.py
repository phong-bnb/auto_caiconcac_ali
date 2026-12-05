"""
Hàng đợi đầu vào an toàn đa luồng (Thread-Safe Input Pools) cho Keyword, Link, Email và SĐT.
Tự động lọc dòng rỗng, lọc trùng giữ nguyên thứ tự và đồng bộ snapshot ra UI.
"""

import threading
from typing import Callable, Dict, List, Optional, Tuple


def clean_unique_lines(raw_source) -> Tuple[List[str], int, int]:
    """
    Chuẩn hóa danh sách dòng đầu vào:
    - Tự động xóa dòng rỗng
    - Xóa dòng bị trùng lặp (không phân biệt hoa thường, giữ nguyên thứ tự đầu)
    Trả về (danh_sách_sạch, số_trùng_đã_xóa, số_rỗng_đã_xóa).
    """
    if isinstance(raw_source, str):
        lines = raw_source.splitlines()
    else:
        lines = list(raw_source or [])

    cleaned: List[str] = []
    seen = set()
    dup_count = 0
    empty_count = 0
    for line in lines:
        val = str(line).strip()
        if not val:
            empty_count += 1
            continue
        key = val.casefold()
        if key in seen:
            dup_count += 1
            continue
        seen.add(key)
        cleaned.append(val)
    return cleaned, dup_count, empty_count


class MultiQueuePool:
    """
    Quản lý đồng thời nhiều hàng đợi (keywords, links, emails, phones).
    - Chế độ 'consume': rút dần từng mục (không trùng giữa các máy), có thể hoàn trả khi lỗi.
    - Chế độ 'shared': dùng chung toàn bộ danh sách cho mọi thiết bị (ví dụ danh sách Link view eBay).
    """

    def __init__(
        self,
        queues: Optional[Dict[str, List[str]]] = None,
        on_pool_changed: Optional[Callable[[Dict[str, List[str]]], None]] = None,
    ):
        self._lock = threading.Lock()
        self._queues: Dict[str, List[str]] = {}
        for k, v in (queues or {}).items():
            cleaned, _, _ = clean_unique_lines(v)
            self._queues[k] = cleaned
        self._on_pool_changed = on_pool_changed

    def set_on_pool_changed(self, callback: Optional[Callable[[Dict[str, List[str]]], None]]) -> None:
        with self._lock:
            self._on_pool_changed = callback

    def _notify_locked(self) -> None:
        if self._on_pool_changed is not None:
            snap = {k: list(v) for k, v in self._queues.items()}
            try:
                self._on_pool_changed(snap)
            except Exception:
                pass

    def snapshot(self) -> Dict[str, List[str]]:
        with self._lock:
            return {k: list(v) for k, v in self._queues.items()}

    def get_list(self, key: str) -> List[str]:
        with self._lock:
            return list(self._queues.get(key, []))

    def acquire(self, key: str) -> Optional[str]:
        """Rút 1 phần tử đầu tiên khỏi hàng đợi `key` (thread-safe)."""
        with self._lock:
            items = self._queues.get(key)
            if not items:
                return None
            val = items.pop(0)
            self._notify_locked()
            return val

    def restore(self, key: str, value: str) -> None:
        """Hoàn trả lại phần tử vào cuối hàng đợi `key` nếu chưa xử lý xong."""
        val = (value or "").strip()
        if not val:
            return
        with self._lock:
            items = self._queues.setdefault(key, [])
            if val.casefold() not in {x.casefold() for x in items}:
                items.append(val)
                self._notify_locked()

    def append_items(self, key: str, raw_items) -> Tuple[int, int, int]:
        """Nạp chồng thêm các phần tử mới vào cuối hàng đợi `key`, tự lọc trùng."""
        cleaned, dup_in, empty_in = clean_unique_lines(raw_items)
        added = 0
        with self._lock:
            items = self._queues.setdefault(key, [])
            existing = {x.casefold() for x in items}
            for item in cleaned:
                if item.casefold() in existing:
                    dup_in += 1
                    continue
                existing.add(item.casefold())
                items.append(item)
                added += 1
            if added > 0:
                self._notify_locked()
        return added, dup_in, empty_in

    def remaining_counts(self) -> Dict[str, int]:
        with self._lock:
            return {k: len(v) for k, v in self._queues.items()}


def split_phone_and_link(raw_line: str) -> Tuple[str, str]:
    """Tách dòng 'sdt|link' thành (sdt, link). Nếu không có '|' trả về (sdt, '')."""
    s = str(raw_line or "").strip()
    if not s:
        return "", ""
    if "|" in s:
        left, _, right = s.partition("|")
        return left.strip(), right.strip()
    return s, ""


class AliPairInputPool:
    """
    Kho dữ liệu 2 cột an toàn đa luồng cho Tạo Acc Ali (SĐT|Link & Email).
    - Hỗ trợ chế độ `Phone` (chỉ rút SĐT hoặc cặp SĐT + Email khi bật Add mail)
      và chế độ `Email` (chỉ rút Email).
    - Hỗ trợ `retry_pairs` khi Re-run fail để giữ đúng cặp SĐT/Email của cùng bản ghi.
    """

    def __init__(
        self,
        col1_items: Optional[List[str]] = None,
        col2_items: Optional[List[str]] = None,
        retry_pairs: Optional[List[Tuple[str, str]]] = None,
        on_pool_changed: Optional[Callable[[List[str], List[str], List[Tuple[str, str]]], None]] = None,
    ):
        self._lock = threading.Lock()
        self._col1, _, _ = clean_unique_lines(col1_items or [])
        self._col2, _, _ = clean_unique_lines(col2_items or [])
        self._retry_pairs: List[Tuple[str, str]] = []
        for p, e in (retry_pairs or []):
            ps, es = str(p).strip(), str(e).strip()
            if ps and es:
                self._retry_pairs.append((ps, es))
        self._inflight_phones: set[str] = set()
        self._inflight_emails: set[str] = set()
        self._on_pool_changed = on_pool_changed

    def set_on_pool_changed(
        self, callback: Optional[Callable[[List[str], List[str], List[Tuple[str, str]]], None]]
    ) -> None:
        with self._lock:
            self._on_pool_changed = callback

    def _notify_locked(self) -> None:
        if self._on_pool_changed is not None:
            try:
                self._on_pool_changed(list(self._col1), list(self._col2), list(self._retry_pairs))
            except Exception:
                pass

    def snapshot(self) -> Tuple[List[str], List[str], List[Tuple[str, str]]]:
        with self._lock:
            return list(self._col1), list(self._col2), list(self._retry_pairs)

    def remaining_counts(self) -> Tuple[int, int]:
        with self._lock:
            return len(self._col1), len(self._col2)

    def _pop_matching_pair_locked(self) -> Optional[Tuple[str, str]]:
        for idx, (rp, re_mail) in enumerate(self._retry_pairs):
            p_idx = next((i for i, x in enumerate(self._col1) if split_phone_and_link(x)[0] == split_phone_and_link(rp)[0] or x == rp), -1)
            e_idx = next((i for i, x in enumerate(self._col2) if x.casefold() == re_mail.casefold()), -1)
            if p_idx >= 0 and e_idx >= 0:
                p_val = self._col1.pop(p_idx)
                e_val = self._col2.pop(e_idx)
                self._retry_pairs.pop(idx)
                return p_val, e_val
        return None

    def acquire_for_mode(self, selected_option: str, add_mail: bool) -> Tuple[bool, str, str]:
        opt = "Email" if str(selected_option).strip().lower() == "email" else "Phone"
        with self._lock:
            if opt == "Email":
                if not self._col2:
                    return False, "", ""
                email = self._col2.pop(0)
                self._inflight_emails.add(email.casefold())
                self._notify_locked()
                return True, "", email

            if add_mail:
                paired = self._pop_matching_pair_locked()
                if paired is not None:
                    p_val, e_val = paired
                    self._inflight_phones.add(p_val.casefold())
                    self._inflight_emails.add(e_val.casefold())
                    self._notify_locked()
                    return True, p_val, e_val
                if not self._col1 or not self._col2:
                    return False, "", ""
                p_val = self._col1.pop(0)
                e_val = self._col2.pop(0)
                self._inflight_phones.add(p_val.casefold())
                self._inflight_emails.add(e_val.casefold())
                self._notify_locked()
                return True, p_val, e_val

            if not self._col1:
                return False, "", ""
            p_val = self._col1.pop(0)
            self._inflight_phones.add(p_val.casefold())
            self._notify_locked()
            return True, p_val, ""

    def complete_items(self, col1_val: str = "", col2_val: str = "") -> None:
        with self._lock:
            if col1_val:
                self._inflight_phones.discard(col1_val.strip().casefold())
            if col2_val:
                self._inflight_emails.discard(col2_val.strip().casefold())

    def restore_items(self, col1_val: str = "", col2_val: str = "") -> None:
        p = str(col1_val or "").strip()
        e = str(col2_val or "").strip()
        with self._lock:
            changed = False
            if p:
                self._inflight_phones.discard(p.casefold())
                if p.casefold() not in {x.casefold() for x in self._col1}:
                    self._col1.append(p)
                    changed = True
            if e:
                self._inflight_emails.discard(e.casefold())
                if e.casefold() not in {x.casefold() for x in self._col2}:
                    self._col2.append(e)
                    changed = True
            if p and e and (p, e) not in self._retry_pairs:
                self._retry_pairs.append((p, e))
                changed = True
            if changed:
                self._notify_locked()

    def append_items(self, col1_items: Optional[List[str]] = None, col2_items: Optional[List[str]] = None) -> Tuple[int, int]:
        added1, added2 = 0, 0
        with self._lock:
            if col1_items:
                c1, _, _ = clean_unique_lines(col1_items)
                seen1 = {x.casefold() for x in self._col1} | self._inflight_phones
                for item in c1:
                    if item.casefold() not in seen1:
                        seen1.add(item.casefold())
                        self._col1.append(item)
                        added1 += 1
            if col2_items:
                c2, _, _ = clean_unique_lines(col2_items)
                seen2 = {x.casefold() for x in self._col2} | self._inflight_emails
                for item in c2:
                    if item.casefold() not in seen2:
                        seen2.add(item.casefold())
                        self._col2.append(item)
                        added2 += 1
            if added1 or added2:
                self._notify_locked()
        return added1, added2
