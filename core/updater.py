"""
Cơ chế kiểm tra phiên bản mới và tự cập nhật ứng dụng (.exe) cho Windows.
Manifest JSON kỳ vọng:
{
  "version": "2.1.2",
  "download_url": "https://.../AliExpressPhoneAutomation.exe",
  "notes": "Ghi chú bản cập nhật"
}
"""

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Callable, Optional, Tuple
from urllib.parse import urlparse

import requests

from config import APP_VERSION


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    download_url: str
    notes: str = ""


def parse_version(version_str: str) -> Tuple[int, ...]:
    """Chuyển chuỗi phiên bản (vd 'v2.1.1' hoặc '2.1.10') thành tuple số nguyên để so sánh."""
    cleaned = str(version_str or "").strip().lstrip("vV")
    parts = []
    for seg in cleaned.split("."):
        digits = "".join(ch for ch in seg if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def is_newer_version(remote_version: str, current_version: str = APP_VERSION) -> bool:
    """Trả về True nếu remote_version mới hơn current_version."""
    r_parts = list(parse_version(remote_version))
    c_parts = list(parse_version(current_version))
    width = max(len(r_parts), len(c_parts))
    r_parts.extend([0] * (width - len(r_parts)))
    c_parts.extend([0] * (width - len(c_parts)))
    return tuple(r_parts) > tuple(c_parts)


def check_for_update(
    manifest_url: str,
    *,
    current_version: str = APP_VERSION,
    timeout: float = 8.0,
    session: Optional[requests.Session] = None,
) -> Optional[UpdateInfo]:
    """Đọc manifest JSON từ manifest_url; trả về UpdateInfo nếu có bản mới hơn."""
    url = str(manifest_url or "").strip()
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Link manifest update phải bắt đầu bằng http:// hoặc https://")

    own_session = session is None
    sess = session or requests.Session()
    try:
        with sess.get(url, timeout=timeout, headers={"Cache-Control": "no-cache"}) as resp:
            resp.raise_for_status()
            data = resp.json()
    finally:
        if own_session:
            sess.close()

    if not isinstance(data, dict):
        return None
    remote_ver = str(data.get("version") or "").strip()
    dl_url = str(data.get("download_url") or data.get("url") or "").strip()
    notes = str(data.get("notes") or data.get("changelog") or "").strip()
    if not remote_ver or not dl_url:
        return None
    if not is_newer_version(remote_ver, current_version):
        return None
    return UpdateInfo(version=remote_ver, download_url=dl_url, notes=notes)


def download_and_launch_updater(
    download_url: str,
    target_exe: Path,
    *,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    timeout: float = 120.0,
    session: Optional[requests.Session] = None,
) -> Path:
    """Tải file .exe mới về cạnh target_exe và khởi chạy script .bat tự thay thế sau khi app thoát."""
    target_exe = Path(target_exe).resolve()
    staged_exe = target_exe.with_name(f"{target_exe.stem}_new{target_exe.suffix}")

    own_session = session is None
    sess = session or requests.Session()
    try:
        with sess.get(download_url, stream=True, timeout=timeout) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            with staged_exe.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=131072):
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        if progress_cb is not None:
                            progress_cb(downloaded, total)
    except Exception:
        if staged_exe.exists():
            try:
                staged_exe.unlink()
            except OSError:
                pass
        raise
    finally:
        if own_session:
            sess.close()

    if not staged_exe.exists() or staged_exe.stat().st_size < 1024:
        raise RuntimeError("File tải về không hợp lệ hoặc bị rỗng.")

    bat_path = Path(tempfile.gettempdir()) / f"apply_update_{os.getpid()}.bat"
    pid = os.getpid()
    bat_content = (
        "@echo off\r\n"
        "timeout /t 2 /nobreak >nul\r\n"
        f"taskkill /F /PID {pid} >nul 2>&1\r\n"
        "timeout /t 1 /nobreak >nul\r\n"
        f'move /y "{staged_exe}" "{target_exe}" >nul\r\n'
        f'start "" "{target_exe}"\r\n'
        'del "%~f0"\r\n'
    )
    bat_path.write_text(bat_content, encoding="utf-8")

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    subprocess.Popen(
        ["cmd.exe", "/c", str(bat_path)],
        creationflags=creationflags,
        close_fds=True,
    )
    return staged_exe
