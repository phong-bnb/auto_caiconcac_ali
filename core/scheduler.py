"""Persisted daily local-time schedule. Missed slots are never replayed."""
import json
import random
import time
from datetime import datetime, timedelta
from pathlib import Path

from config import BASE_DIR


def make_schedule(day, settings, rng=random):
    start = datetime.combine(day, datetime.min.time()) + timedelta(hours=settings["start_hour"])
    end = datetime.combine(day, datetime.min.time()) + timedelta(hours=settings["end_hour"])
    count = settings["sessions_per_day"]
    if count < 1 or not 0 <= settings["start_hour"] < settings["end_hour"] <= 24:
        raise ValueError("Khung giờ hoặc số phiên không hợp lệ")
    span = (end - start).total_seconds() / count
    reserve = settings["session_minutes"] * 60 + settings["prompt_timeout_seconds"]
    if span < reserve:
        raise ValueError("Khung giờ quá ngắn cho số phiên và thời gian chờ popup.")
    return [{"at": (start + timedelta(seconds=i * span + rng.uniform(0, span - reserve))).isoformat(),
             "status": "pending"} for i in range(count)]


def save_state(path, state):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    temporary.replace(path)


def run_scheduler(settings, callback, path=None):
    path = Path(path or (BASE_DIR / "schedule_state.json"))
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    announced_day = None
    while True:
        now = datetime.now()
        day = now.date().isoformat()
        if state.get("day") != day:
            state = {"day": day, "slots": make_schedule(now.date(), settings)}
            save_state(path, state)
        if announced_day != day:
            print("Lịch hôm nay (giờ PC): " + ", ".join(datetime.fromisoformat(s["at"]).strftime("%H:%M:%S") for s in state["slots"]), flush=True)
            announced_day = day
        for slot in state["slots"]:
            if slot["status"] != "pending":
                continue
            due = datetime.fromisoformat(slot["at"])
            now = datetime.now()
            if now < due:
                continue
            expires = due + timedelta(seconds=settings["prompt_timeout_seconds"])
            if now >= expires:
                slot["status"] = "missed"
                save_state(path, state)
                print(f"Bỏ qua phiên đã lỡ lúc {due:%H:%M:%S}.", flush=True)
                continue
            slot["status"] = "started"
            save_state(path, state)
            slot["status"] = callback((expires - now).total_seconds())
            save_state(path, state)
        time.sleep(1)
