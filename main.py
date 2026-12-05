"""Run AliExpress 2-minute view + account registration on Firefox Android devices."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import random
import sys

from config import (
    BASE_DIR,
    BROWSE_CATEGORIES,
    DEFAULT_BROWSER,
    SCHEDULE,
    SEARCH_KEYWORDS,
    VIEW_BEFORE_REG_MINUTES,
)
from core.account_pool import (
    AccountResultStore,
    create_mail_pool,
    create_phone_pool,
    ensure_data_files_exist,
    load_device_reset_configs,
)
from core.adb_manager import ADBDevice, list_connected_devices
from core.keyword_prompt import ask_keyword
from core.scenarios import run_device_session
from core.scheduler import run_scheduler


@contextmanager
def single_instance(lock_path=None):
    import msvcrt
    path = Path(lock_path) if lock_path else (BASE_DIR / "scheduler.lock")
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


def worker_task(
    device_id,
    keyword,
    minutes,
    browser=DEFAULT_BROWSER,
    category=None,
    *,
    mail_pool=None,
    phone_pool=None,
    result_store=None,
    reset_spec=None,
    do_reset=True,
    do_reg=True,
):
    try:
        device = ADBDevice(device_id, browser=browser)
        return run_device_session(
            device,
            keyword["keywords"],
            minutes * 60,
            add_watchlist=keyword.get("watchlist", True),
            category=category,
            mail_pool=mail_pool,
            phone_pool=phone_pool,
            result_store=result_store,
            reset_spec=reset_spec,
            do_reset=do_reset,
            do_reg=do_reg,
        )
    except Exception as exc:
        print(f"[{device_id}] Failed: {exc}", flush=True)
        return False


def run_once(
    minutes,
    max_workers,
    prompt_timeout,
    browser=DEFAULT_BROWSER,
    category=None,
    *,
    keywords_override=None,
    no_prompt=False,
    do_reset=True,
    do_reg=True,
    changer=None,
):
    ensure_data_files_exist()
    if keywords_override:
        kw_list = [k.strip() for k in keywords_override.split(",") if k.strip()]
        keyword = {"keywords": kw_list or [random.choice(SEARCH_KEYWORDS)], "watchlist": True}
    elif no_prompt:
        picks = random.sample(SEARCH_KEYWORDS, k=min(2, len(SEARCH_KEYWORDS)))
        keyword = {"keywords": picks, "watchlist": True}
    else:
        keyword = ask_keyword(minutes, prompt_timeout)
        if keyword is None:
            print("Session skipped: dialog closed or timed out.", flush=True)
            return "skipped"

    devices = list_connected_devices()
    if not devices:
        print("No ready ADB devices. Check USB connection.", flush=True)
        return "failed"

    mail_pool = create_mail_pool()
    phone_pool = create_phone_pool()
    if do_reg and mail_pool.remaining() == 0:
        print("Kho data/mails.txt dang trong. Vui long them mail theo format email|pass|refresh_token|client_id.", flush=True)
        return "failed"

    result_store = AccountResultStore()
    device_specs = load_device_reset_configs()
    if changer:
        from config import RESET_CONFIG
        RESET_CONFIG["changer_tool"] = changer

    print(
        f"Running {minutes:g}m AliExpress view + {'Reg Acc' if do_reg else 'View Only'} "
        f"on {len(devices)} devices ({browser}). Mails={mail_pool.remaining()}, Phones={phone_pool.remaining()}",
        flush=True,
    )
    with ThreadPoolExecutor(max_workers=min(max_workers, len(devices))) as executor:
        futures = [
            executor.submit(
                worker_task,
                dev_id,
                keyword,
                minutes,
                browser,
                category,
                mail_pool=mail_pool,
                phone_pool=phone_pool,
                result_store=result_store,
                reset_spec=device_specs.get(dev_id),
                do_reset=do_reset,
                do_reg=do_reg,
            )
            for dev_id in devices
        ]
        results = [future.result() for future in futures]
    print(f"Finished: {sum(1 for r in results if r)}/{len(results)} devices succeeded.", flush=True)
    return "completed" if all(results) else "failed"


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="AliExpress Firefox 2m View + Reg Acc Automation")
    parser.add_argument("--gui", action="store_true", help="Mở giao diện Desktop 3 Tab (Quản lý 20 máy + scrcpy + DB)")
    parser.add_argument("--schedule", action="store_true", help="Keep the random daily scheduler running")
    parser.add_argument("--minutes", type=float, default=VIEW_BEFORE_REG_MINUTES, help="View duration before reg (default 2)")
    parser.add_argument("--loops", type=int, default=1, help="Number of view+reg batches to run")
    parser.add_argument("--max-workers", type=int, default=25)
    parser.add_argument("--category", choices=BROWSE_CATEGORIES, default=None, help="Optional AliExpress category before search")
    parser.add_argument("--browser", default="firefox", help="firefox (mặc định), chrome, opera, brave, samsung hoặc package")
    parser.add_argument("--keywords", default="", help="Từ khóa cách nhau bằng dấu phẩy (bỏ qua popup)")
    parser.add_argument("--no-prompt", action="store_true", help="Không hiện popup nhập từ khóa, tự chọn từ khóa ngẫu nhiên")
    parser.add_argument("--no-reset", action="store_true", help="Bỏ qua bước OneChanger/MiChanger + clear Firefox")
    parser.add_argument("--view-only", action="store_true", help="Chỉ view 2 phút + thích/add cart, không reg acc")
    parser.add_argument("--changer", choices=["OneChanger", "MiChanger", "none"], default=None)
    args = parser.parse_args()

    if not 0 < args.minutes <= 1440 or args.loops < 1 or args.max_workers < 1:
        parser.error("minutes must be in (0, 1440]; loops and max-workers must be >= 1")
    if args.schedule and args.loops != 1:
        parser.error("Do not combine --loops with --schedule")

    browser = BROWSER_ALIASES.get((args.browser or "firefox").lower(), args.browser or DEFAULT_BROWSER)
    settings = dict(SCHEDULE, session_minutes=args.minutes)

    # Mở giao diện Desktop đầy đủ khi chạy trực tiếp hoặc truyền --gui
    if args.gui or len(sys.argv) == 1:
        from core.gui_app import launch_gui
        with single_instance():
            return launch_gui()

    try:
        with single_instance():
            if args.schedule:
                print("Waiting for schedule. Keep this process open and PC awake.", flush=True)
                run_scheduler(
                    settings,
                    lambda timeout: run_once(
                        args.minutes,
                        args.max_workers,
                        timeout,
                        browser,
                        args.category,
                        keywords_override=args.keywords,
                        no_prompt=args.no_prompt,
                        do_reset=not args.no_reset,
                        do_reg=not args.view_only,
                        changer=args.changer,
                    ),
                )
            else:
                for loop_idx in range(args.loops):
                    if not args.view_only and create_mail_pool().remaining() == 0:
                        print(f"[Loop {loop_idx + 1}] Kho data/mails.txt đã hết mail -> Dừng vòng lặp.", flush=True)
                        break
                    run_once(
                        args.minutes,
                        args.max_workers,
                        settings["prompt_timeout_seconds"],
                        browser,
                        args.category,
                        keywords_override=args.keywords,
                        no_prompt=args.no_prompt,
                        do_reset=not args.no_reset,
                        do_reg=not args.view_only,
                        changer=args.changer,
                    )
    except KeyboardInterrupt:
        print("Stopping. Active workers finish safely.")
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    exit_code = main()
    if getattr(sys, "frozen", False) and len(sys.argv) == 1 and sys.stdin and sys.stdin.isatty():
        try:
            input("\nNhan Enter de thoat...")
        except EOFError:
            pass
    sys.exit(exit_code)
