"""Khởi chạy giao diện Desktop 3 Tab cho eBay Phone Automation."""

import sys


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    from core.gui_app import launch_gui
    return launch_gui()


if __name__ == "__main__":
    sys.exit(main())
