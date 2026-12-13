"""
Tích hợp CapMonster Cloud API (https://api.capmonster.cloud) để tự động giải Captcha
trên màn hình điện thoại Android (Slider & Grid/reCAPTCHA/hCaptcha).
"""

import base64
from io import BytesIO
import random
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

from config import CAPMONSTER_CONFIG

_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


class CapMonsterError(RuntimeError):
    """Lỗi trả về từ CapMonster Cloud API."""


def pil_image_to_base64(img: "Image.Image", fmt: str = "PNG") -> str:
    buf = BytesIO()
    img.save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class CapMonsterClient:
    """Client gọi CapMonster Cloud API (getBalance, createTask, getTaskResult)."""

    def __init__(
        self,
        api_key: str,
        api_url: str = CAPMONSTER_CONFIG["api_url"],
        timeout: float = 60.0,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.api_url = (api_url or "https://api.capmonster.cloud").rstrip("/")
        self.timeout = max(10.0, float(timeout))
        self._session = session or requests.Session()

    def _post(self, path: str, payload: Dict[str, Any], req_timeout: float = 20.0) -> Dict[str, Any]:
        if not self.api_key:
            raise CapMonsterError("Chưa cấu hình CapMonster API Key.")
        url = f"{self.api_url}/{path.lstrip('/')}"
        resp = self._session.post(url, json=payload, timeout=req_timeout)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise CapMonsterError(f"Phản hồi CapMonster không hợp lệ: {data}")
        if int(data.get("errorId") or 0) != 0:
            code = data.get("errorCode") or "UNKNOWN_ERROR"
            desc = data.get("errorDescription") or ""
            raise CapMonsterError(f"{code}: {desc}".strip(": "))
        return data

    def get_balance(self) -> float:
        data = self._post("getBalance", {"clientKey": self.api_key})
        return float(data.get("balance") or 0.0)

    def create_task(self, task: Dict[str, Any]) -> str:
        data = self._post("createTask", {"clientKey": self.api_key, "task": task})
        task_id = str(data.get("taskId") or "").strip()
        if not task_id:
            raise CapMonsterError("CapMonster không trả về taskId.")
        return task_id

    def get_task_result(
        self,
        task_id: str,
        timeout: Optional[float] = None,
        poll_interval: float = 1.5,
    ) -> Dict[str, Any]:
        deadline = time.monotonic() + (self.timeout if timeout is None else float(timeout))
        while time.monotonic() < deadline:
            data = self._post("getTaskResult", {"clientKey": self.api_key, "taskId": task_id})
            status = str(data.get("status") or "").lower()
            if status == "ready":
                return dict(data.get("solution") or {})
            time.sleep(max(0.5, float(poll_interval)))
        raise CapMonsterError(f"Quá thời gian chờ CapMonster giải task {task_id}.")

    def solve_complex_image(
        self,
        images_b64: List[str],
        task_class: str,
        metadata: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        task: Dict[str, Any] = {
            "type": "ComplexImageTask",
            "class": task_class,
            "imagesBase64": list(images_b64),
        }
        if metadata:
            task["metadata"] = dict(metadata)
        task_id = self.create_task(task)
        return self.get_task_result(task_id, timeout=timeout)


def _parse_bounds(bounds_str: str) -> Optional[Tuple[int, int, int, int]]:
    m = _BOUNDS_RE.search(bounds_str or "")
    if not m:
        return None
    x1, y1, x2, y2 = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1, y1, x2, y2)


def _node_label(node: Any) -> str:
    if not hasattr(node, "get"):
        return ""
    return " ".join(
        part
        for part in (
            str(node.get("text", "") or "").strip(),
            str(node.get("content-desc", "") or "").strip(),
        )
        if part
    ).strip()


def _capture_screen_pil(device) -> Optional["Image.Image"]:
    if Image is None:
        return None
    try:
        u2_getter = getattr(device, "get_u2", None)
        u2 = u2_getter() if callable(u2_getter) else None
        if u2 is not None:
            img = u2.screenshot()
            if img is not None:
                return img.convert("RGB")
    except Exception:
        pass
    try:
        from core.u2_driver import capture_device_screenshot

        ok, path = capture_device_screenshot(device.device_id)
        if ok and path:
            with Image.open(path) as im:
                return im.convert("RGB")
    except Exception:
        pass
    return None


def _detect_captcha_kind(nodes: List[Any]) -> Tuple[str, str]:
    texts: List[str] = []
    for n in nodes:
        if not hasattr(n, "get"):
            continue
        lbl = _node_label(n)
        rid = str(n.get("resource-id", "") or "")
        if lbl:
            texts.append(lbl)
        if rid:
            texts.append(rid)
    joined = " | ".join(texts).lower()

    if any(k in joined for k in ("please slide to verify", "slide to verify", "nc_1_n1z", "baxia", "slider")):
        return ("slider", "")

    prompt = ""
    for t in texts:
        tl = t.lower()
        if any(p in tl for p in ("select all", "click each", "verify you", "containing", "squares with")):
            prompt = t
            break

    if "hcaptcha" in joined:
        return ("hcaptcha", prompt)
    if "recaptcha" in joined or "select all" in joined or "squares with" in joined:
        return ("recaptcha", prompt)
    if prompt:
        return ("recaptcha", prompt)
    return ("recognition", "")


def _find_slider_track(nodes: List[Any], screen_w: int, screen_h: int) -> Tuple[int, int, int, int]:
    """Trả về (start_x, center_y, end_x, track_top_y) của thanh trượt."""
    track_bounds: Optional[Tuple[int, int, int, int]] = None
    thumb_bounds: Optional[Tuple[int, int, int, int]] = None

    for n in nodes:
        if not hasattr(n, "get"):
            continue
        b = _parse_bounds(str(n.get("bounds", "") or ""))
        if not b:
            continue
        x1, y1, x2, y2 = b
        w, h = x2 - x1, y2 - y1
        lbl = _node_label(n).lower()
        rid = str(n.get("resource-id", "") or "").lower()

        if any(k in lbl or k in rid for k in (">>", "nc_1_n1z", "btn_slide", "slide_btn")):
            if w < screen_w * 0.45 and h < screen_h * 0.2:
                thumb_bounds = b
        if any(k in lbl or k in rid for k in ("please slide to verify", "slide to verify", "nc_1_n1t", "nc_1__scale_text")):
            if w > screen_w * 0.45 and h < screen_h * 0.2:
                track_bounds = b

    if track_bounds and thumb_bounds:
        tx1, ty1, tx2, ty2 = track_bounds
        bx1, by1, bx2, by2 = thumb_bounds
        return ((bx1 + bx2) // 2, (by1 + by2) // 2, max(tx2 - 12, bx2 + 80), ty1)
    if track_bounds:
        tx1, ty1, tx2, ty2 = track_bounds
        cy = (ty1 + ty2) // 2
        return (tx1 + max(24, (tx2 - tx1) // 12), cy, tx2 - 12, ty1)
    if thumb_bounds:
        bx1, by1, bx2, by2 = thumb_bounds
        cy = (by1 + by2) // 2
        return ((bx1 + bx2) // 2, cy, int(screen_w * 0.88), by1)

    return (int(screen_w * 0.16), int(screen_h * 0.52), int(screen_w * 0.84), int(screen_h * 0.48))


def _human_drag(device, x1: int, y1: int, x2: int, y2: int) -> None:
    u2_getter = getattr(device, "get_u2", None)
    u2 = u2_getter() if callable(u2_getter) else None
    if u2 is not None and hasattr(u2, "touch"):
        try:
            u2.touch.down(x1, y1)
            steps = 16
            for i in range(1, steps + 1):
                t = i / steps
                # Ease-out để giống thao tác tay thật
                ease = 1.0 - (1.0 - t) ** 2
                cur_x = int(x1 + (x2 - x1) * ease)
                cur_y = int(y1 + (y2 - y1) * t + random.randint(-2, 2))
                u2.touch.move(cur_x, cur_y)
                time.sleep(random.uniform(0.02, 0.045))
            u2.touch.up(x2, y2)
            return
        except Exception:
            pass
    device.swipe(x1, y1, x2, y2, duration=750)


def _is_still_captcha(device) -> bool:
    from core.captcha_handler import is_captcha_present

    return is_captcha_present(device)


def _solve_slider_captcha(
    device,
    client: CapMonsterClient,
    log: Callable[[str], None],
) -> bool:
    screen_w, screen_h = device.get_screen_size()
    for attempt in range(1, 4):
        nodes = device.ui_nodes()
        start_x, cy, end_x, top_y = _find_slider_track(nodes, screen_w, screen_h)
        target_x = end_x

        img = _capture_screen_pil(device)
        if img is not None and top_y > int(screen_h * 0.25):
            # Nếu phía trên thanh trượt có khung ảnh puzzle, gửi vùng ảnh cho CapMonster phân tích
            crop_top = max(0, top_y - int(screen_h * 0.35))
            crop_box = (max(0, start_x - 40), crop_top, min(img.width, end_x + 40), top_y)
            if crop_box[2] - crop_box[0] > 100 and crop_box[3] - crop_box[1] > 80:
                try:
                    cropped = img.crop(crop_box)
                    sol = client.solve_complex_image(
                        [pil_image_to_base64(cropped)],
                        task_class="recognition",
                        metadata={"Task": "slider"},
                        timeout=30.0,
                    )
                    ans = sol.get("answer")
                    if isinstance(ans, list) and ans and isinstance(ans[0], dict) and "x" in ans[0]:
                        cand = crop_box[0] + int(ans[0]["x"])
                        if start_x + 30 < cand <= end_x + 20:
                            target_x = cand
                except CapMonsterError as exc:
                    log(f"[{device.device_id}] [CapMonster-Slider] Fallback kéo hết thanh ({exc})")
                except Exception:
                    pass

        log(f"[{device.device_id}] [CapMonster] Kéo thanh trượt lần {attempt}/3: ({start_x},{cy}) -> ({target_x},{cy})")
        _human_drag(device, start_x, cy, target_x, cy)
        time.sleep(2.2)
        if not _is_still_captcha(device):
            return True
    return False


def _find_grid_and_verify_bounds(
    nodes: List[Any],
    screen_w: int,
    screen_h: int,
) -> Tuple[Tuple[int, int, int, int], Optional[Tuple[int, int]]]:
    verify_center: Optional[Tuple[int, int]] = None
    grid_box: Optional[Tuple[int, int, int, int]] = None

    for n in nodes:
        if not hasattr(n, "get"):
            continue
        b = _parse_bounds(str(n.get("bounds", "") or ""))
        if not b:
            continue
        x1, y1, x2, y2 = b
        lbl = _node_label(n).lower()
        if any(lbl == k or k in lbl for k in ("verify", "next", "submit", "confirm", "xác minh", "tiếp")):
            if (x2 - x1) < screen_w * 0.6 and (y2 - y1) < screen_h * 0.2:
                verify_center = ((x1 + x2) // 2, (y1 + y2) // 2)
        if "table" in str(n.get("class", "")).lower() or "grid" in str(n.get("resource-id", "")).lower():
            if (x2 - x1) > screen_w * 0.45 and (y2 - y1) > screen_w * 0.45:
                grid_box = b

    if grid_box is None:
        gx1 = int(screen_w * 0.12)
        gx2 = int(screen_w * 0.88)
        gw = gx2 - gx1
        gy1 = int(screen_h * 0.30)
        gy2 = min(int(screen_h * 0.78), gy1 + gw)
        grid_box = (gx1, gy1, gx2, gy2)

    return grid_box, verify_center


def _solve_grid_captcha(
    device,
    client: CapMonsterClient,
    kind: str,
    prompt: str,
    log: Callable[[str], None],
) -> bool:
    screen_w, screen_h = device.get_screen_size()
    task_class = "hcaptcha" if kind == "hcaptcha" else "recaptcha"

    for rnd in range(1, 5):
        nodes = device.ui_nodes()
        grid_box, verify_center = _find_grid_and_verify_bounds(nodes, screen_w, screen_h)
        gx1, gy1, gx2, gy2 = grid_box
        dim = 4 if "squares" in prompt.lower() or "4x4" in prompt.lower() else 3

        img = _capture_screen_pil(device)
        if img is None:
            log(f"[{device.device_id}] [CapMonster] Không chụp được ảnh màn hình thiết bị.")
            return False

        cropped = img.crop((max(0, gx1), max(0, gy1), min(img.width, gx2), min(img.height, gy2)))
        try:
            sol = client.solve_complex_image(
                [pil_image_to_base64(cropped)],
                task_class=task_class,
                metadata={
                    "Task": prompt or "Select all matching images",
                    "Grid": f"{dim}x{dim}",
                },
            )
        except Exception as exc:
            log(f"[{device.device_id}] [CapMonster] Lỗi giải ảnh vòng {rnd}: {exc}")
            return False

        ans = sol.get("answer")
        tapped = 0
        cell_w = (gx2 - gx1) / dim
        cell_h = (gy2 - gy1) / dim

        if isinstance(ans, list):
            if ans and isinstance(ans[0], bool):
                for idx, hit in enumerate(ans[: dim * dim]):
                    if hit:
                        r_idx, c_idx = divmod(idx, dim)
                        tx = int(gx1 + (c_idx + 0.5) * cell_w)
                        ty = int(gy1 + (r_idx + 0.5) * cell_h)
                        device.tap(tx, ty)
                        tapped += 1
                        time.sleep(0.25)
            elif ans and isinstance(ans[0], dict):
                for pt in ans:
                    if "x" in pt and "y" in pt:
                        device.tap(gx1 + int(pt["x"]), gy1 + int(pt["y"]))
                        tapped += 1
                        time.sleep(0.25)
            elif ans and isinstance(ans[0], int):
                one_based = any(v >= dim * dim for v in ans)
                for raw_idx in ans:
                    idx = raw_idx - 1 if one_based else raw_idx
                    if 0 <= idx < dim * dim:
                        r_idx, c_idx = divmod(idx, dim)
                        tx = int(gx1 + (c_idx + 0.5) * cell_w)
                        ty = int(gy1 + (r_idx + 0.5) * cell_h)
                        device.tap(tx, ty)
                        tapped += 1
                        time.sleep(0.25)

        log(f"[{device.device_id}] [CapMonster] Vòng {rnd}: đã chọn {tapped} ô, bấm Verify...")
        if verify_center is not None:
            device.tap(verify_center[0], verify_center[1])
        else:
            device.tap(int(gx2 - cell_w * 0.45), min(screen_h - 40, gy2 + 55))
        time.sleep(2.5)
        if not _is_still_captcha(device):
            return True
    return False


def solve_captcha_on_device(
    device,
    api_key: str,
    *,
    api_url: str = CAPMONSTER_CONFIG["api_url"],
    timeout: float = float(CAPMONSTER_CONFIG.get("timeout", 60.0)),
    log_fn: Optional[Callable[[str], None]] = None,
    client: Optional[CapMonsterClient] = None,
) -> bool:
    """
    Tự động nhận diện loại Captcha (Slider hoặc Grid/reCAPTCHA/hCaptcha) và giải qua CapMonster API.
    Trả về True nếu đã vượt qua Captcha, False nếu thất bại.
    """
    log = log_fn or (lambda msg: print(msg, flush=True))
    key = (api_key or "").strip()
    if not key and client is None:
        log(f"[{device.device_id}] [CapMonster] Thiếu API Key -> bỏ qua thiết bị.")
        return False

    cm_client = client or CapMonsterClient(api_key=key, api_url=api_url, timeout=timeout)
    nodes = device.ui_nodes()
    kind, prompt = _detect_captcha_kind(nodes)
    log(f"[{device.device_id}] [CapMonster] Phát hiện loại Captcha: {kind}")

    if kind == "slider":
        return _solve_slider_captcha(device, cm_client, log)
    return _solve_grid_captcha(device, cm_client, kind, prompt, log)
