"""Per-worker time budget and stop-signal support, shared by waits and ADB commands."""
from contextvars import ContextVar
import time

deadline = ContextVar("session_deadline", default=None)
stop_signal = ContextVar("session_stop_signal", default=None)


class SessionExpired(Exception):
    pass


class SessionStopped(Exception):
    """Raised when the user clicks Stop in the GUI."""
    pass


def check_stopped():
    ev = stop_signal.get()
    if ev is not None and ev.is_set():
        raise SessionStopped("Stopped by user")


def remaining():
    check_stopped()
    end = deadline.get()
    if end is None:
        return float("inf")
    seconds = end - time.monotonic()
    if seconds <= 0:
        raise SessionExpired()
    return seconds


def sleep(seconds):
    check_stopped()
    total = min(seconds, remaining())
    ev = stop_signal.get()
    if ev is None:
        time.sleep(total)
    else:
        ev.wait(timeout=max(0.0, total))
    remaining()
