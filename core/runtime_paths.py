"""
Quản lý đường dẫn tài nguyên (adb.exe, scrcpy.exe, scrcpy-server, icon, logs, db, config)
cho dự án eBay Phone Automation. Hỗ trợ tự động dò tìm từ thư mục dự án, %LOCALAPPDATA%,
Android SDK, WinGet, Scoop hoặc PATH hệ thống.
"""

import inspect
import os
import shutil
import sys
from pathlib import Path
from typing import FrozenSet, Optional, Tuple


_LOG_WRAPPER_FUNC_NAMES: FrozenSet[str] = frozenset({
    "_log",
    "log",
    "resolve_log_caller_tag",
    "append_log",
    "write_log_to_file",
    "_on_log",
    "on_log",
})


def is_frozen_exe() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_app_dir() -> Path:
    if is_frozen_exe():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def get_resources_dir() -> Optional[Path]:
    app_dir = get_app_dir()
    candidates = [
        app_dir / "Resources",
        app_dir / "adb",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "Resources")
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        candidates.append(Path(local_app_data) / "AutoPhone" / "Resources")
    for cand in candidates:
        if cand.is_dir():
            return cand.resolve()
    return None


def find_bundled_tool(tool_name: str) -> Optional[Path]:
    names = [tool_name]
    if os.name == "nt" and not tool_name.lower().endswith(".exe"):
        names.insert(0, f"{tool_name}.exe")

    app_dir = get_app_dir()
    search_dirs = [
        app_dir / "Resources",
        app_dir / "adb",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        search_dirs.append(Path(meipass) / "Resources")
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        search_dirs.append(Path(local_app_data) / "AutoPhone" / "Resources")

    for root in search_dirs:
        if not root.is_dir():
            continue
        for name in names:
            direct = root / name
            if direct.is_file():
                return direct.resolve()
        for name in names:
            for found in root.rglob(name):
                if found.is_file():
                    return found.resolve()
    return None


def find_adb_executable() -> Optional[str]:
    env_adb = os.environ.get("ADB_PATH") or os.environ.get("ADBUTILS_ADB_PATH")
    if env_adb and Path(env_adb).is_file():
        return str(Path(env_adb).resolve())

    # Khi chạy bản đóng gói --onefile, chép adb.exe & DLL ra %LOCALAPPDATA%\AutoPhone\Resources
    # để tiến trình adb daemon không khóa thư mục tạm _MEI của PyInstaller.
    meipass = getattr(sys, "_MEIPASS", None)
    local_app = os.environ.get("LOCALAPPDATA", "")
    if meipass and local_app:
        mei_res = Path(meipass) / "Resources"
        if (mei_res / "adb.exe").is_file():
            target_res = Path(local_app) / "AutoPhone" / "Resources"
            try:
                target_res.mkdir(parents=True, exist_ok=True)
                for fname in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll"):
                    src = mei_res / fname
                    dst = target_res / fname
                    if src.is_file() and (not dst.is_file() or dst.stat().st_size != src.stat().st_size):
                        shutil.copy2(src, dst)
            except Exception:
                pass

    bundled = find_bundled_tool("adb.exe" if os.name == "nt" else "adb")
    if bundled and bundled.is_file():
        return str(bundled)

    which_adb = shutil.which("adb")
    if which_adb and Path(which_adb).is_file():
        return str(Path(which_adb).resolve())

    common = [
        Path.home() / "Downloads" / "platform-tools-latest-windows" / "platform-tools" / "adb.exe",
        Path.home() / "AppData" / "Local" / "Android" / "Sdk" / "platform-tools" / "adb.exe",
        Path("C:/platform-tools/adb.exe"),
        Path("C:/adb/adb.exe"),
    ]
    for cand in common:
        if cand.is_file():
            return str(cand.resolve())
    return None


def find_scrcpy_executable(custom_path: str = "") -> Optional[str]:
    custom = (custom_path or "").strip()
    if custom:
        p = Path(custom)
        if not p.is_absolute():
            p = get_app_dir() / p
        if p.is_file():
            return str(p.resolve())

    bundled = find_bundled_tool("scrcpy.exe" if os.name == "nt" else "scrcpy")
    if bundled and bundled.is_file():
        return str(bundled)

    which_scrcpy = shutil.which("scrcpy")
    if which_scrcpy and Path(which_scrcpy).is_file():
        return str(Path(which_scrcpy).resolve())

    if os.name == "nt":
        roots = []
        local_app = os.environ.get("LOCALAPPDATA", "")
        user_prof = os.environ.get("USERPROFILE", "")
        prog_data = os.environ.get("ProgramData", r"C:\ProgramData")
        if local_app:
            roots.append(Path(local_app) / "Microsoft" / "WinGet" / "Packages")
        if user_prof:
            roots.append(Path(user_prof) / "scoop" / "apps")
        if prog_data:
            roots.append(Path(prog_data) / "chocolatey" / "lib")
        roots.extend([Path("C:/scrcpy"), get_app_dir()])

        for root in roots:
            if not root.is_dir():
                continue
            for cand in root.rglob("scrcpy.exe"):
                if cand.is_file():
                    return str(cand.resolve())
    return None


def setup_bundled_environment() -> Optional[Path]:
    """Đưa thư mục chứa adb.exe / scrcpy.exe vào đầu PATH và thiết lập ADBUTILS_ADB_PATH."""
    adb_exe = find_adb_executable()
    scrcpy_exe = find_scrcpy_executable()
    extra_dirs = []
    res_dir = get_resources_dir()
    if res_dir:
        extra_dirs.append(str(res_dir))
    if adb_exe:
        adb_dir = str(Path(adb_exe).parent)
        if adb_dir not in extra_dirs:
            extra_dirs.insert(0, adb_dir)
        os.environ.setdefault("ADBUTILS_ADB_PATH", adb_exe)
        os.environ.setdefault("ADB", adb_exe)
    if scrcpy_exe:
        sc_dir = str(Path(scrcpy_exe).parent)
        if sc_dir not in extra_dirs:
            extra_dirs.append(sc_dir)

    if extra_dirs:
        current_path = os.environ.get("PATH", "")
        parts = [p for p in current_path.split(os.pathsep) if p]
        merged = extra_dirs + [p for p in parts if p not in extra_dirs]
        os.environ["PATH"] = os.pathsep.join(merged)
    return res_dir


def find_app_icon_paths() -> Tuple[Optional[Path], Optional[Path]]:
    app_dir = get_app_dir()
    search_dirs = [app_dir, app_dir / "Resources"]
    res_dir = get_resources_dir()
    if res_dir and res_dir not in search_dirs:
        search_dirs.append(res_dir)
    ico_path = None
    png_path = None
    for d in search_dirs:
        if ico_path is None and (d / "app_icon.ico").is_file():
            ico_path = (d / "app_icon.ico").resolve()
        if png_path is None and (d / "app_icon.png").is_file():
            png_path = (d / "app_icon.png").resolve()
    return ico_path, png_path


def resolve_log_caller_tag() -> str:
    frame = inspect.currentframe()
    try:
        cur = frame.f_back if frame else None
        while cur is not None:
            func_name = cur.f_code.co_name
            if func_name not in _LOG_WRAPPER_FUNC_NAMES:
                mod = Path(cur.f_code.co_filename).stem or "app"
                if func_name == "<module>":
                    return f"[{mod}:{cur.f_lineno}]"
                return f"[{mod}.{func_name}:{cur.f_lineno}]"
            cur = cur.f_back
    except Exception:
        pass
    finally:
        del frame
    return "[app:0]"
