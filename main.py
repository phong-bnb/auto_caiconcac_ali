"""Run a keyword session now, or keep the daily scheduler open."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import sys

from config import SCHEDULE, BROWSE_CATEGORIES
from core.adb_manager import ADBDevice, list_connected_devices
from core.keyword_prompt import ask_keyword
from core.scenarios import run_device_session
from core.scheduler import run_scheduler


@contextmanager
def single_instance(lock_path=None):
    import msvcrt
    path = Path(lock_path) if lock_path else Path(__file__).resolve().with_name("scheduler.lock")
    with path.open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Another main.py is running. Close it first.") from exc
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


BROWSER_ALIASES = {
    "firefox": "org.mozilla.firefox",
    "chrome": "com.android.chrome",
    "opera": "com.opera.browser",
    "brave": "com.brave.browser",
    "samsung": "com.sec.android.app.sbrowser",
}


def worker_task(device_id, keyword, minutes, browser=None, category="Fashion"):
    try:
        device = ADBDevice(device_id, browser=browser) if browser else ADBDevice(device_id)
        return run_device_session(device, keyword["keywords"], minutes * 60,
                                  add_watchlist=keyword["watchlist"], category=category)
    except Exception as exc:
        print(f"[{device_id}] Failed: {exc}", flush=True)
        return False


def run_once(minutes, max_workers, prompt_timeout, browser=None, category="Fashion"):
    keyword = ask_keyword(minutes, prompt_timeout)
    if keyword is None:
        print("Session skipped: dialog closed or timed out.", flush=True)
        return "skipped"
    devices = list_connected_devices()
    if not devices:
        print("No ready ADB devices. Check USB connection.", flush=True)
        return "failed"
    print(f"Running {minutes:g} minutes on {len(devices)} devices. Keyword: {keyword}", flush=True)
    with ThreadPoolExecutor(max_workers=min(max_workers, len(devices))) as executor:
        futures = [executor.submit(worker_task, device, keyword, minutes, browser, category) for device in devices]
        results = [future.result() for future in futures]
    print(f"Finished: {sum(results)}/{len(results)} devices without reported errors. UI outcomes are not fully verified.", flush=True)
    return "completed" if all(results) else "failed"


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="eBay keyword popup and timed sessions")
    parser.add_argument("--schedule", action="store_true", help="Keep the random daily scheduler running")
    parser.add_argument("--minutes", type=float, default=SCHEDULE["session_minutes"])
    parser.add_argument("--loops", type=int, default=1, help="Immediate sessions; a fresh keyword popup for each")
    parser.add_argument("--max-workers", type=int, default=25)
    parser.add_argument("--category", choices=BROWSE_CATEGORIES, default="Fashion",
                        help="Danh mục xem trước khi tìm kiếm")
    parser.add_argument("--browser", help="firefox, chrome, opera, brave, samsung hoặc tên package Android")
    args = parser.parse_args()
    if not 0 < args.minutes <= 1440 or args.loops < 1 or args.max_workers < 1:
        parser.error("minutes must be in (0, 1440]; loops and max-workers must be >= 1")
    if args.schedule and args.loops != 1:
        parser.error("Do not combine --loops with --schedule")
    browser = BROWSER_ALIASES.get((args.browser or "").lower(), args.browser)
    settings = dict(SCHEDULE, session_minutes=args.minutes)
    try:
        with single_instance():
            if args.schedule:
                print("Waiting for schedule. Keep this process open and PC awake.", flush=True)
                run_scheduler(settings, lambda timeout: run_once(args.minutes, args.max_workers, timeout, browser, args.category))
            else:
                for _ in range(args.loops):
                    run_once(args.minutes, args.max_workers, settings["prompt_timeout_seconds"], browser, args.category)
    except KeyboardInterrupt:
        print("Stopping. Active workers finish at their session deadline.")
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
