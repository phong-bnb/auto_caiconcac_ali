"""
Kịch bản tự động hóa AliExpress Web Mobile trên Firefox:
1. Reset thiết bị (OneChanger/MiChanger + Wi-Fi + clear Firefox) nếu bật.
2. Giai đoạn View sản phẩm (mặc định 2 phút = 120 giây):
   - Mở trang chủ AliExpress, lướt xem tự nhiên hoặc tìm kiếm từ khóa.
   - Bấm vào sản phẩm thật dựa trên UI bounds, xác nhận đã vào trang chi tiết (/item/).
   - Vuốt xem ảnh, cuộn đọc mô tả/đánh giá, và thực hiện Thích (Wishlist) hoặc Thêm vào giỏ hàng (Add to Cart).
   - Tự động phát hiện Captcha/Slider và tạm dừng chờ xử lý thủ công.
3. Giai đoạn Reg Acc AliExpress:
   - Dùng kho Mail (dongvanfb.net) và Phone dự phòng (sms222.us) để tạo tài khoản & lưu kết quả.
"""

import html
import random
import re
import time

from config import (
    ALI_CATEGORIES,
    DELAYS,
    PROBABILITIES,
    SEARCH_KEYWORDS,
    SESSION_LIMITS,
    VIEW_BEFORE_REG_MINUTES,
)
from core.account_pool import (
    AccountResultStore,
    create_mail_pool,
    create_phone_pool,
    load_device_reset_configs,
)
from core.aliexpress_reg import register_aliexpress_account
from core.captcha_handler import handle_captcha_if_needed
from core.device_reset import reset_device
from core.human_motion import get_natural_swipe_coords, random_delay
from core.session_timer import SessionExpired, SessionStopped, check_stopped, deadline, sleep


def _get_dim(device):
    w = device.width if isinstance(getattr(device, "width", None), (int, float)) else 1080
    h = device.height if isinstance(getattr(device, "height", None), (int, float)) else 2400
    return int(w), int(h)


def ensure_browser_foreground(device):
    """Đảm bảo trình duyệt Firefox luôn ở tiền cảnh nếu lỡ bị thu nhỏ."""
    try:
        device.wake_screen()
    except Exception:
        pass
    try:
        browser = getattr(device, "detected_browser", None) or "org.mozilla.firefox"
        device.launch_app(browser)
    except Exception:
        pass


def _bounds(node):
    b = list(map(int, re.findall(r"\d+", node.get("bounds") or "")))
    if len(b) == 4 and b[2] > b[0] and b[3] > b[1]:
        return b
    return None


def find_clickable_product_items(device):
    """
    Tìm các thẻ sản phẩm AliExpress đang hiển thị trên màn hình từ cây UI XML.
    Ưu tiên các ảnh/link sản phẩm có tiêu đề rõ ràng hoặc thẻ chứa giá/lượt bán,
    loại bỏ thanh tìm kiếm, nút lọc và banner quảng cáo.
    """
    w, h = _get_dim(device)
    top, bottom = int(h * 0.16), int(h * 0.86)
    nodes = device.ui_nodes()
    candidates = []
    seen = set()

    ignored_tokens = (
        "search", "filter", "sort", "sign in", "register", "aliexpress",
        "logo", "banner", "category", "free shipping banner", "cart", "home",
    )

    def add(node, title):
        b = _bounds(node)
        if not b or (b[3] - b[1]) < 70 or (b[2] - b[0]) < 80:
            return
        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        clean_title = html.unescape(title or "").strip()
        if not clean_title or len(clean_title) < 10:
            return
        low = clean_title.lower()
        if any(low == tok or low.startswith(tok + " ") for tok in ignored_tokens):
            return
        if top <= cy <= bottom and clean_title not in seen:
            seen.add(clean_title)
            candidates.append((cx, cy, clean_title))

    # 1. Ảnh sản phẩm có mô tả/alt đủ dài trong WebView/GeckoView
    for n in nodes:
        cls = n.get("class") or ""
        text = (n.get("text") or "").strip()
        desc = (n.get("content-desc") or "").strip()
        if cls.endswith("Image"):
            label = text if len(text) >= 14 else desc
            if len(label) >= 14:
                add(n, label)

    # 2. Thẻ clickable có tiêu đề sản phẩm dài hoặc chứa ký hiệu giá ($ / ₫ / US $)
    if not candidates:
        for n in nodes:
            if n.get("clickable") != "true":
                continue
            label = ((n.get("text") or "") or (n.get("content-desc") or "")).strip()
            if len(label) >= 18 or ("$" in label and len(label) >= 6):
                add(n, label)

    candidates.sort(key=lambda item: item[1])
    return candidates


def leave_product_page(device, max_presses=3):
    """Bấm Back cho tới khi rời trang chi tiết sản phẩm AliExpress."""
    for attempt in range(max_presses):
        device.press_back()
        sleep(random.uniform(2.0, 3.2))
        if device.is_on_product_page() is not True:
            return True
        print(f"[{device.device_id}] Vẫn ở trang sản phẩm sau Back lần {attempt + 1}, bấm Back thêm...", flush=True)
    return False


def view_product_detail(device, engagement_state=None):
    """
    Tương tác trên trang chi tiết sản phẩm AliExpress:
    - Đọc giá & tiêu đề
    - Vuốt xem ảnh gallery
    - Cuộn đọc mô tả/review
    - Bấm Thích (Wishlist) hoặc Thêm vào giỏ hàng (Add to Cart)
    - Back về danh sách
    """
    w, h = _get_dim(device)
    ensure_browser_foreground(device)
    print(f"[{device.device_id}] Đang xem chi tiết sản phẩm AliExpress...", flush=True)

    if not handle_captcha_if_needed(device):
        return

    # 1. Dừng đọc thông tin đầu trang
    sleep(random.uniform(2.5, 4.5))

    # 2. Vuốt xem ảnh gallery sản phẩm
    if random.random() < PROBABILITIES["view_photo_gallery"]:
        photo_count = random.randint(2, 3)
        print(f"[{device.device_id}] Vuốt xem {photo_count} ảnh sản phẩm.", flush=True)
        for _ in range(photo_count):
            sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="left")
            device.swipe(sx, sy, ex, ey, dur)
            random_delay(DELAYS["viewing_photo"])

    # 3. Cuộn đọc mô tả & đánh giá
    if random.random() < PROBABILITIES["scroll_down_reviews"]:
        scroll_times = random.randint(1, 3)
        print(f"[{device.device_id}] Cuộn đọc mô tả / đánh giá sản phẩm.", flush=True)
        for _ in range(scroll_times):
            sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="up")
            device.swipe(sx, sy, ex, ey, dur)
            random_delay(DELAYS["between_swipes"])
        random_delay(DELAYS["reading_product"])

    # 4. Bấm Thích hoặc Thêm vào giỏ hàng
    need_engage = (
        engagement_state is not None and engagement_state.get("remaining", 0) > 0
    ) or (random.random() < PROBABILITIES["like_or_cart"])
    if need_engage:
        action_status = device.like_or_add_to_cart()
        print(f"[{device.device_id}] Thích / Thêm giỏ hàng: {action_status}", flush=True)
        if action_status in ("added_to_cart", "liked") and engagement_state is not None:
            engagement_state["remaining"] = max(0, engagement_state.get("remaining", 0) - 1)
            engagement_state["done_count"] = engagement_state.get("done_count", 0) + 1

    # 5. Cuộn ngược lên nhẹ rồi Back về danh sách
    if random.random() < PROBABILITIES["scroll_back_up"]:
        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="down")
        device.swipe(sx, sy, ex, ey, dur)
        sleep(1.0)

    sleep(random.uniform(1.0, 2.0))
    leave_product_page(device)
    ensure_browser_foreground(device)


def open_product_and_view(device, tap_x, tap_y, engagement_state=None, max_wait_seconds=7):
    """Chạm vào sản phẩm và xác nhận đã vào PDP trước khi tương tác."""
    w, _h = _get_dim(device)
    print(f"[{device.device_id}] Bấm mở sản phẩm tại ({tap_x}, {tap_y})...", flush=True)
    device.tap(tap_x, tap_y)

    entered_pdp = False
    start = time.monotonic()
    while time.monotonic() - start < max_wait_seconds:
        sleep(1.0)
        if device.is_on_product_page():
            entered_pdp = True
            break

    if not entered_pdp:
        device.tap(int(w * 0.25), tap_y)
        retry_start = time.monotonic()
        while time.monotonic() - retry_start < 5.0:
            sleep(1.0)
            if device.is_on_product_page():
                entered_pdp = True
                break

    if entered_pdp:
        print(f"[{device.device_id}] Đã vào trang chi tiết sản phẩm AliExpress.", flush=True)
        view_product_detail(device, engagement_state)
    else:
        print(f"[{device.device_id}] Chưa vào được trang sản phẩm, bỏ qua.", flush=True)


def open_visible_product(device, engagement_state=None, viewed=None, prefer_random=False):
    items = [i for i in find_clickable_product_items(device) if viewed is None or i[2] not in viewed]
    if not items:
        return False
    target = random.choice(items) if prefer_random else items[0]
    if viewed is not None:
        viewed.add(target[2])
    print(f"[{device.device_id}] Chọn sản phẩm: '{target[2][:45]}'", flush=True)
    open_product_and_view(device, target[0], target[1], engagement_state)
    return True


def browse_search_results(device, engagement_state=None):
    """Duyệt danh sách sản phẩm AliExpress, mở xem chi tiết và Thích / Add to Cart."""
    w, h = _get_dim(device)
    num_products = random.randint(
        SESSION_LIMITS["min_products_per_session"],
        SESSION_LIMITS["max_products_per_session"],
    )
    viewed = set()
    for idx in range(num_products):
        print(f"[{device.device_id}] Đang duyệt danh sách AliExpress (Sản phẩm {idx + 1}/{num_products})...", flush=True)
        handle_captcha_if_needed(device)
        if device.is_on_product_page() is True:
            leave_product_page(device)

        if not open_visible_product(device, engagement_state, viewed, prefer_random=(idx > 0)):
            print(f"[{device.device_id}] Chưa thấy thẻ sản phẩm phù hợp, cuộn thêm...", flush=True)

        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="up")
        device.swipe(sx, sy, ex, ey, dur)
        sleep(random.uniform(1.8, 3.0))


def search_and_browse_flow(device, keyword=None, engagement_state=None):
    keyword = keyword or random.choice(SEARCH_KEYWORDS)
    print(f"[{device.device_id}] Tìm kiếm trên AliExpress: '{keyword}'", flush=True)
    device.search_keyword(keyword)
    random_delay(DELAYS["after_search"])
    handle_captcha_if_needed(device)
    browse_search_results(device, engagement_state)


def warmup_home(device, seconds=5):
    """Mở trang chủ AliExpress và vuốt xem nhẹ trước khi tìm sản phẩm."""
    w, h = _get_dim(device)
    try:
        device.wake_screen()
    except Exception:
        pass
    device.open_home_feed()
    sleep(seconds)
    handle_captcha_if_needed(device)
    for _ in range(2):
        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="up")
        device.swipe(sx, sy, ex, ey, dur)
        sleep(random.uniform(1.2, 2.2))


def run_aliexpress_view_phase(device, keywords=None, duration_seconds=120, category=None):
    """
    Chạy giai đoạn View AliExpress trong `duration_seconds` giây (mặc định 2 phút = 120s).
    Đảm bảo kết thúc đúng thời gian mà không làm ngắt giai đoạn Reg Acc phía sau.
    """
    token = deadline.set(time.monotonic() + duration_seconds if duration_seconds else None)
    kw_list = [keywords] if isinstance(keywords, str) else list(keywords or [random.choice(SEARCH_KEYWORDS)])
    clean_kws = [k.strip() for k in kw_list if k and k.strip()] or [random.choice(SEARCH_KEYWORDS)]
    engagement_state = {"remaining": 2, "done_count": 0}

    try:
        print(f"[{device.device_id}] Bắt đầu giai đoạn View AliExpress ({duration_seconds / 60:.1f} phút)...", flush=True)
        warmup_home(device, seconds=4)

        if category and category in ALI_CATEGORIES:
            device.open_category(category)
            sleep(random.uniform(3.0, 5.0))
            browse_search_results(device, engagement_state)

        for kw in clean_kws:
            search_and_browse_flow(device, kw, engagement_state)

        while duration_seconds is not None:
            browse_search_results(device, engagement_state)
    except SessionExpired:
        print(
            f"[{device.device_id}] Đã hoàn tất {duration_seconds / 60:.1f} phút View AliExpress "
            f"(Thích/Add Cart: {engagement_state['done_count']} lần).",
            flush=True,
        )
    finally:
        deadline.reset(token)
    return engagement_state


def run_device_session(
    device,
    keyword=None,
    duration_seconds=None,
    add_watchlist=True,
    category=None,
    *,
    links=None,
    shuffle_links=True,
    image_swipes=3,
    scroll_steps=3,
    dwell_seconds=12,
    mail_pool=None,
    phone_pool=None,
    result_store=None,
    reset_spec=None,
    changer_base_url=None,
    do_reset=True,
    do_reg=True,
    password="",
    reg_record_out=None,
    log_fn=None,
):
    """
    Chu trình đầy đủ trên 1 máy Android dùng Firefox:
      1. Reset thiết bị (OneChanger/MiChanger + Wi-Fi + clear Firefox) nếu bật.
      2. View AliExpress trong `duration_seconds` (ưu tiên mở danh sách `links` sản phẩm nếu có,
         hoặc tìm theo từ khóa/danh mục), bấm Thích hoặc Thêm vào giỏ hàng.
      3. Reg Acc AliExpress bằng kho Mail (dongvanfb.net) & Phone dự phòng (sms222.us).
    """
    view_secs = duration_seconds if duration_seconds is not None else int(VIEW_BEFORE_REG_MINUTES * 60)
    browser_info = getattr(device, "detected_browser", None) or "org.mozilla.firefox"
    _emit_log(device, f"Khởi chạy phiên AliExpress | Trình duyệt: {browser_info}", log_fn)

    # 1. Reset trước phiên
    if do_reset:
        specs = reset_spec if reset_spec is not None else load_device_reset_configs().get(device.device_id)
        reset_device(device, reset_spec=specs, changer_base_url=changer_base_url, log_fn=log_fn)

    # 2. View sản phẩm (ưu tiên Link SP nếu có) + Thích / Thêm giỏ hàng
    clean_links = [str(u).strip() for u in (links or []) if str(u).strip()]
    try:
        if clean_links:
            _emit_log(device, f"Bắt đầu lướt View {len(clean_links)} Link SP trước khi Reg...", log_fn)
            rate = 25 if add_watchlist else 0
            run_view_links_session(
                device,
                clean_links,
                duration_seconds=view_secs,
                reset_browser=False,
                shuffle_links=shuffle_links,
                image_swipes=image_swipes,
                scroll_steps=scroll_steps,
                dwell_seconds=dwell_seconds,
                add_cart_rate=rate,
                add_watchlist_rate=rate,
                loop_forever=False,
                log_fn=log_fn,
            )
        else:
            run_aliexpress_view_phase(
                device,
                keywords=keyword,
                duration_seconds=view_secs,
                category=category,
            )
    except SessionStopped:
        _emit_log(device, "Đã dừng phiên theo yêu cầu.", log_fn)
        return False

    if not do_reg:
        return True

    check_stopped()

    # 3. Reg Acc bằng kho Mail & Phone
    m_pool = mail_pool if mail_pool is not None else create_mail_pool()
    p_pool = phone_pool if phone_pool is not None else create_phone_pool()
    store = result_store if result_store is not None else AccountResultStore()

    return register_aliexpress_account(
        device,
        m_pool,
        p_pool,
        store,
        password=password,
        log_fn=log_fn,
        record_out=reg_record_out,
    )


def _emit_log(device, msg, log_fn=None):
    full = f"[{device.device_id}] {msg}"
    if log_fn is not None:
        try:
            log_fn(full)
            return
        except Exception:
            pass
    print(full, flush=True)


def run_view_links_session(
    device,
    links,
    *,
    duration_seconds=None,
    reset_browser=False,
    shuffle_links=True,
    image_swipes=3,
    scroll_steps=3,
    dwell_seconds=12,
    add_cart_rate=0,
    add_watchlist_rate=0,
    cart_button_labels=None,
    loop_forever=False,
    stop_event=None,
    log_fn=None,
):
    """
    Chế độ View theo danh sách Link sản phẩm (hỗ trợ cả AliExpress & eBay):
    - Tùy chọn reset trình duyệt trước/sau mỗi vòng
    - Xáo trộn thứ tự link riêng từng máy
    - Vuốt xem album ảnh, cuộn mô tả, dừng xem
    - Bấm Thích / Watchlist và Add to Cart theo tỉ lệ %
    """
    clean_links = [str(u).strip() for u in (links or []) if str(u).strip()]
    stats = {
        "viewed": 0,
        "watchlist_added": 0,
        "cart_added": 0,
        "captcha_hit": False,
        "status": "success",
        "notes": "",
    }
    if not clean_links:
        stats["status"] = "fail"
        stats["notes"] = "Danh sách Link rỗng"
        return stats

    w, h = _get_dim(device)
    token = deadline.set(time.monotonic() + duration_seconds if duration_seconds else None)
    labels = cart_button_labels or ["Add to cart", "Add to basket", "Thêm vào giỏ"]
    try:
        try:
            device.wake_screen()
        except Exception:
            pass

        if reset_browser and hasattr(device, "close_browser"):
            _emit_log(device, "Reset phiên trình duyệt trước khi bắt đầu...", log_fn)
            device.close_browser(clear_data=True)
            sleep(1.5)

        pass_idx = 0
        while True:
            if stop_event is not None and stop_event.is_set():
                stats["status"] = "stopped"
                break
            pass_idx += 1
            order = list(clean_links)
            if shuffle_links:
                random.shuffle(order)

            for link in order:
                if stop_event is not None and stop_event.is_set():
                    stats["status"] = "stopped"
                    return stats
                url = link if "://" in link else f"https://{link}"
                _emit_log(device, f"Mở link (Vòng {pass_idx}): {url}", log_fn)
                device.launch_url(url)
                sleep(random.uniform(2.0, 3.5))

                if not handle_captcha_if_needed(device):
                    stats["captcha_hit"] = True
                    stats["status"] = "captcha"
                    stats["notes"] = f"Bỏ qua do Captcha tại {url}"
                    return stats

                for _ in range(max(0, int(image_swipes))):
                    if stop_event is not None and stop_event.is_set():
                        stats["status"] = "stopped"
                        return stats
                    sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="left")
                    device.swipe(sx, sy, ex, ey, dur)
                    sleep(random.uniform(1.2, 2.5))

                for _ in range(max(0, int(scroll_steps))):
                    if stop_event is not None and stop_event.is_set():
                        stats["status"] = "stopped"
                        return stats
                    sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="up")
                    device.swipe(sx, sy, ex, ey, dur)
                    sleep(random.uniform(1.4, 2.8))

                wait_sec = max(1.0, float(dwell_seconds)) * random.uniform(0.8, 1.2)
                sleep(wait_sec)

                if add_watchlist_rate > 0 and random.uniform(0, 100) < float(add_watchlist_rate):
                    w_res = device.add_to_watchlist()
                    _emit_log(device, f"Thích/Wishlist: {w_res}", log_fn)
                    if w_res in ("added", "unconfirmed", "liked"):
                        stats["watchlist_added"] += 1

                if add_cart_rate > 0 and random.uniform(0, 100) < float(add_cart_rate):
                    if hasattr(device, "add_to_cart"):
                        c_res = device.add_to_cart(labels)
                        _emit_log(device, f"Add to Cart: {c_res}", log_fn)
                        if c_res in ("added", "added_to_cart"):
                            stats["cart_added"] += 1

                stats["viewed"] += 1

            if not loop_forever:
                break
            if reset_browser and hasattr(device, "close_browser"):
                _emit_log(device, "Hết danh sách link -> Reset trình duyệt & lặp vòng mới...", log_fn)
                device.close_browser(clear_data=True)
                sleep(2.0)

    except SessionExpired:
        _emit_log(device, "Hết thời gian phiên View Link.", log_fn)
    except SessionStopped:
        stats["status"] = "stopped"
        _emit_log(device, "Đã dừng theo yêu cầu.", log_fn)
    except Exception as exc:
        stats["status"] = "fail"
        stats["notes"] = str(exc)
        _emit_log(device, f"Lỗi khi View Link: {exc}", log_fn)
    finally:
        deadline.reset(token)
    return stats
