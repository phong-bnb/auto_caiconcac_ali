"""Per-worker time budget, shared by waits and ADB commands."""
import time
from contextvars import ContextVar

deadline = ContextVar("session_deadline", default=None)


class SessionExpired(Exception):
    pass


def remaining():
    end = deadline.get()
    if end is None:
        return float("inf")
    seconds = end - time.monotonic()
    if seconds <= 0:
        raise SessionExpired()
    return seconds


def sleep(seconds):
    time.sleep(min(seconds, remaining()))
    remaining()
