"""
Module chứa các kịch bản hành vi tự động (Scenarios) trên nền tảng eBay Web Mobile.
Mô phỏng chu trình tương tác thực tế của người dùng:
1. Mở trang chủ eBay trên trình duyệt web di động
2. Bấm vào Category Tag (ví dụ: Fashion, Selling, Electronics...) trên trang chủ để xem danh mục
3. Lướt xem các item trong category, bấm xem chi tiết 1-2 item, lướt ảnh, cuộn đọc mô tả rồi Back về
4. Cuộn lên đầu trang danh mục
5. Bắt đầu tìm kiếm theo danh sách từ khóa và duyệt sâu kết quả
6. Tự động phát hiện Captcha và tạm dừng để người dùng xử lý trên điện thoại
"""

import html
import random
import re
import time
from core.session_timer import deadline, SessionExpired, sleep
from core.human_motion import (
    random_delay,
    get_natural_swipe_coords,
    get_natural_tap_coords
)
from core.captcha_handler import handle_captcha_if_needed
from config import (
    SEARCH_KEYWORDS,
    EBAY_CATEGORIES,
    DELAYS,
    PROBABILITIES,
    SESSION_LIMITS
)


def _get_dim(device):
    w = device.width if isinstance(getattr(device, "width", None), (int, float)) else 1080
    h = device.height if isinstance(getattr(device, "height", None), (int, float)) else 2400
    return int(w), int(h)


def ensure_browser_foreground(device):
    """Đảm bảo trình duyệt luôn ở màn hình trước nếu lỡ bị thu nhỏ."""
    try:
        device.wake_screen()
    except Exception:
        pass
    try:
        browser = getattr(device, "detected_browser", None) or "com.opera.browser"
        device.launch_app(browser)
    except Exception:
        pass


def view_product_detail(device, watch_state=None):
    """
    Kịch bản tương tác khi đang ở trang chi tiết sản phẩm trên web.
    """
    w, h = _get_dim(device)
    ensure_browser_foreground(device)
    print(f"[{device.device_id}] Đang xem chi tiết sản phẩm...")
    
    # Kiểm tra Captcha nếu có
    if not handle_captcha_if_needed(device):
        return
    
    # 1. Tạm dừng đọc tiêu đề & giá
    sleep(random.uniform(3.0, 5.0))
    if watch_state is not None and watch_state.get("remaining", 0) > 0:
        status = device.add_to_watchlist()
        print(f"[{device.device_id}] Watchlist: {status}")
        if status in ("added", "unconfirmed"):
            watch_state["remaining"] -= 1
    
    # 2. Xem album ảnh (nếu trúng xác suất)
    if random.random() < PROBABILITIES["view_photo_gallery"]:
        photo_count = random.randint(2, 3)
        print(f"[{device.device_id}] Vuốt xem {photo_count} ảnh trong gallery.")
        for _ in range(photo_count):
            sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="left")
            device.swipe(sx, sy, ex, ey, dur)
            random_delay(DELAYS["viewing_photo"])
            
    # 3. Cuộn nhẹ xuống đọc mô tả (1-2 lần an toàn trong vùng giữa màn hình)
    if random.random() < PROBABILITIES["scroll_down_reviews"]:
        scroll_times = random.randint(1, 2)
        print(f"[{device.device_id}] Cuộn đọc thông tin mô tả sản phẩm.")
        for _ in range(scroll_times):
            sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="up")
            device.swipe(sx, sy, ex, ey, dur)
            random_delay(DELAYS["between_swipes"])
            
        random_delay(DELAYS["reading_product"])
        
    # 4. Cuộn ngược lên trên một chút trong vùng an toàn
    if random.random() < PROBABILITIES["scroll_back_up"]:
        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="down")
        device.swipe(sx, sy, ex, ey, dur)
        random_delay(DELAYS["between_swipes"])
            
    # 5. Bấm Back để quay lại danh sách; nếu Back chỉ đóng gallery/banner thì bấm thêm (tối đa 3 lần)
    sleep(random.uniform(1.5, 2.5))
    leave_product_page(device)
    ensure_browser_foreground(device)


def leave_product_page(device, max_presses=3):
    """Bấm Back cho tới khi rời trang chi tiết sản phẩm. Trả về True nếu đã rời."""
    for attempt in range(max_presses):
        device.press_back()
        sleep(random.uniform(2.5, 4.0))
        if device.is_on_product_page() is not True:
            return True
        print(f"[{device.device_id}] Vẫn ở trang sản phẩm sau Back lần {attempt + 1}, bấm Back thêm...")
    return False


ITEM_CARD_ID = re.compile(r"^item[0-9a-f]+$")


def _bounds(node):
    b = list(map(int, re.findall(r"\d+", node.get("bounds") or "")))
    if len(b) == 4 and b[2] > b[0] and b[3] > b[1]:
        return b
    return None


def find_clickable_product_items(device):
    """
    Tìm các sản phẩm đang hiển thị trên màn hình từ cây giao diện.
    1. Ưu tiên thẻ sản phẩm eBay (resource-id dạng item<hex>), bấm vào ảnh thumbnail của thẻ.
    2. Nếu không có, lấy các ảnh (Image) có alt text đủ dài — thường là tên sản phẩm.
    Không có sản phẩm nào thì trả về [] để không bấm bừa vào nút lọc/banner.
    """
    w, h = _get_dim(device)
    top, bottom = int(h * 0.15), int(h * 0.85)
    nodes = device.ui_nodes()
    candidates = []
    seen = set()

    def add(node, title):
        b = _bounds(node)
        if not b or b[3] - b[1] < 80:
            return
        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        if top <= cy <= bottom and title not in seen:
            seen.add(title)
            candidates.append((cx, cy, title))

    for card in nodes:
        if not ITEM_CARD_ID.match(card.get("resource-id") or ""):
            continue
        title = (card.get("text") or "").strip()
        targets = [n for n in card.iter("node")
                   if (n.get("class") or "").endswith("Image") and len((n.get("text") or "").strip()) >= 12]
        if targets:
            add(targets[0], targets[0].get("text").strip() or title)

    if not candidates:
        # Thẻ sản phẩm trên trang danh mục: có nút "Watch <tên>" và link tên sản phẩm
        titles = [html.unescape((n.get("text") or "")[6:]).strip() for n in nodes
                  if (n.get("text") or "").startswith("Watch ") and (n.get("class") or "").endswith("ToggleButton")]
        for n in nodes:
            desc = html.unescape(n.get("content-desc") or "").strip()
            if n.get("clickable") == "true" and len(desc) >= 12 and any(t.startswith(desc[:20]) for t in titles):
                add(n, desc)

    if not candidates:
        ignored = ("sponsored", "ebay live", "shop ", "sign in", "logo", "banner")
        for n in nodes:
            text = (n.get("text") or "").strip()
            if ((n.get("class") or "").endswith("Image") and len(text) >= 20
                    and not any(k in text.lower() for k in ignored)):
                add(n, text)

    candidates.sort(key=lambda item: item[1])
    return candidates


CATEGORY_HEADINGS = ("shop top categories", "shop by category")


def find_category_tiles(device):
    """
    Các ô danh mục con đang hiển thị: [(x, y, tên)].
    - Trang /d/ (Fashion): node 'Shop top categories' chứa các ô (content-desc = tên).
    - Trang /b/ (Electronics, Home & Garden): tiêu đề 'Shop by Category' rồi một ListView chứa các ô (text = tên).
    """
    w, h = _get_dim(device)
    top, bottom = int(h * 0.15), int(h * 0.85)
    nodes = device.ui_nodes()
    tiles = []

    def add(node, name):
        b = _bounds(node)
        if not name or name.lower() in CATEGORY_HEADINGS or node.get("clickable") != "true" or not b:
            return
        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        if top <= cy <= bottom and all(t[2] != name for t in tiles):
            tiles.append((cx, cy, name))

    for idx, node in enumerate(nodes):
        text = (node.get("text") or "").strip().lower()
        desc = (node.get("content-desc") or "").strip().lower()
        if text in CATEGORY_HEADINGS and len(list(node.iter("node"))) > 1:
            for n in node.iter("node"):
                add(n, (n.get("content-desc") or "").strip())
        elif desc in CATEGORY_HEADINGS or text in CATEGORY_HEADINGS:
            for following in nodes[idx + 1: idx + 8]:
                if (following.get("class") or "").endswith("ListView"):
                    for n in following:
                        add(n, (n.get("text") or "").strip())
                    break
    return tiles


def tap_search_button(device):
    """Bấm nút tìm kiếm của eBay nếu thấy trên giao diện. Trả về True nếu đã bấm."""
    for n in device.ui_nodes():
        label = ((n.get("text") or "") + " " + (n.get("content-desc") or "")).strip().lower()
        if label in ("search ebay", "search") and n.get("clickable") == "true" and _bounds(n):
            device.tap_node(n)
            return True
    return False


def open_visible_product(device, watch_state=None, viewed=None, prefer_random=False):
    """Mở một sản phẩm đang hiển thị (chưa xem trong lượt này). Trả về True nếu đã bấm."""
    items = [i for i in find_clickable_product_items(device) if viewed is None or i[2] not in viewed]
    if not items:
        print(f"[{device.device_id}] Không thấy sản phẩm nào trên màn hình, bỏ qua lượt bấm.")
        return False
    target = random.choice(items) if prefer_random else items[0]
    if viewed is not None:
        viewed.add(target[2])
    print(f"[{device.device_id}] Chọn sản phẩm: '{target[2][:45]}' tại ({target[0]}, {target[1]})")
    open_product_and_view(device, target[0], target[1], watch_state)
    return True


def open_product_and_view(device, tap_x, tap_y, watch_state=None, max_wait_seconds=6):
    """
    Bấm mở sản phẩm và XÁC THỰC 100% đã vào trang chi tiết sản phẩm (PDP - ebay.com/itm/...) trước khi xem.
    Nếu trang load lâu hoặc bấm trượt, sẽ tự động chờ và thử lại.
    Nếu không mở được, sẽ KHÔNG bấm Back bừa bãi để tránh bị thoát ra ngoài.
    """
    w, h = _get_dim(device)
    print(f"[{device.device_id}] Bấm mở sản phẩm tại ({tap_x}, {tap_y})...")
    device.tap(tap_x, tap_y)
    
    # Chờ và nhận diện trạng thái xem đã vào PDP chưa
    entered_pdp = False
    start_time = time.monotonic()
    while time.monotonic() - start_time < max_wait_seconds:
        sleep(1.0)
        if device.is_on_product_page():
            entered_pdp = True
            break
            
    # Nếu chưa vào (có thể do trang web load chậm hoặc bấm trượt), thử bấm lại vào ảnh thumbnail bên trái
    if not entered_pdp:
        print(f"[{device.device_id}] Đang chờ trang tải hoặc thử bấm lại vào sản phẩm...")
        retry_x = int(w * 0.25)
        retry_y = tap_y
        device.tap(retry_x, retry_y)
        retry_start = time.monotonic()
        while time.monotonic() - retry_start < 5.0:
            sleep(1.0)
            if device.is_on_product_page():
                entered_pdp = True
                break
                
    if entered_pdp:
        print(f"[{device.device_id}] ĐÃ XÁC NHẬN: Vào đúng trang chi tiết sản phẩm (PDP)!")
        view_product_detail(device, watch_state)
    else:
        print(f"[{device.device_id}] Chưa vào được trang chi tiết sản phẩm (vẫn ở danh sách), bỏ qua không bấm Back.")


def explore_category_flow(device, category_name="Fashion", watch_state=None):
    """
    Kịch bản khám phá Category Tag trên trang chủ (Ảnh 1 -> Ảnh 2 -> Ảnh 3 -> Ảnh 4/5):
    1. Vuốt ngang trên thanh Category Tags bar ở trang chủ để lướt xem các tag.
    2. Bấm chọn tag Fashion trên thanh tags để mở trang danh mục Fashion (Ảnh 2).
    3. Cuộn đúng 3 lần để tới phần 'Shop top categories' (Ảnh 3).
    4. Bấm chọn 1 danh mục (ví dụ: Men's / Designer handbags) để mở trang danh mục con.
    5. Trên trang danh mục con: cuộn 3 lần xuống (qua banner/brand) để tới danh sách sản phẩm thật sự (Ảnh 5).
    6. Bấm chọn Sản phẩm 1 -> XÁC NHẬN đã vào PDP -> xem chi tiết (ảnh, giá, mô tả) -> Back về danh sách.
    7. Bấm chọn Sản phẩm 2 -> XÁC NHẬN đã vào PDP -> xem chi tiết -> Back về danh sách.
    8. Bấm Back 1 lần nữa để quay về trang danh mục Fashion chính.
    9. Cuộn ngược lên đầu trang danh mục Fashion (Ảnh 2) và chạm vào biểu tượng kính lúp tìm kiếm.
    """
    w, h = _get_dim(device)
    cat = category_name or "Fashion"
    ensure_browser_foreground(device)
    
    # 1. Vuốt ngang thanh Category Tags trên trang chủ
    print(f"[{device.device_id}] Vuốt ngang lướt xem thanh Category Tags trên trang chủ...")
    y_tag_bar = int(h * random.uniform(0.260, 0.275))
    start_x = int(w * random.uniform(0.82, 0.88))
    end_x = int(w * random.uniform(0.20, 0.28))
    duration = random.randint(450, 600)
    device.swipe(start_x, y_tag_bar, end_x, y_tag_bar + random.randint(-5, 5), duration)
    sleep(random.uniform(2.0, 3.0))
    
    # 2. Bấm thanh Category Tags rồi mở trang danh mục đã chọn
    print(f"[{device.device_id}] Bấm chọn Category Tag: '{cat}' trên thanh tags...")
    tap_x = int(w * random.uniform(0.60, 0.72))
    device.tap(tap_x, y_tag_bar)
    sleep(random.uniform(2.0, 3.0))
    
    # Đảm bảo trang danh mục được mở
    device.open_category(cat)
    sleep(random.uniform(4.5, 6.0))
    ensure_browser_foreground(device)
    handle_captcha_if_needed(device)
    
    # 3. Cuộn tới khối 'Shop top categories' / 'Shop by category' và bấm một ô danh mục con dựa trên cây giao diện
    tiles = []
    for attempt in range(5):
        tiles = find_category_tiles(device)
        if tiles:
            break
        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="up")
        device.swipe(sx, sy, ex, ey, dur)
        sleep(random.uniform(2.0, 2.8))

    entered_subcat = False
    if tiles:
        tile = random.choice(tiles)
        print(f"[{device.device_id}] Bấm danh mục con '{tile[2]}' trong '{cat}'...")
        device.tap(tile[0], tile[1])
        start_time = time.monotonic()
        while time.monotonic() - start_time < 8.0:
            sleep(1.0)
            if device.is_on_subcategory_page():
                entered_subcat = True
                break
    else:
        print(f"[{device.device_id}] Không thấy ô danh mục con, ở lại trang '{cat}'.")

    if entered_subcat:
        print(f"[{device.device_id}] ĐÃ XÁC NHẬN: Vào danh mục con thành công!")
    ensure_browser_foreground(device)
    handle_captcha_if_needed(device)

    # 4. Cuộn tới khi thấy sản phẩm (trang danh mục thường có banner/ô danh mục phía trên)
    print(f"[{device.device_id}] Cuộn tìm sản phẩm trong danh mục...")
    viewed = set()
    opened = 0
    for attempt in range(10):
        if opened >= 2:
            break
        if find_clickable_product_items(device):
            if open_visible_product(device, watch_state, viewed, prefer_random=True):
                opened += 1
                handle_captcha_if_needed(device)
        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="up")
        device.swipe(sx, sy, ex, ey, dur)
        sleep(random.uniform(2.0, 2.8))
    if not opened:
        print(f"[{device.device_id}] Không tìm thấy sản phẩm trong danh mục, chuyển sang tìm kiếm.")

    # 8. Bấm Back để quay từ trang danh mục con về lại trang danh mục Fashion chính
    print(f"[{device.device_id}] Bấm Back để quay lại trang danh mục '{cat}' chính...")
    sleep(random.uniform(1.5, 2.5))
    device.press_back()
    sleep(random.uniform(3.0, 4.5))
    ensure_browser_foreground(device)
    handle_captcha_if_needed(device)
    
    # 9. Cuộn ngược lại 3 lần lên đầu trang danh mục Fashion (như Ảnh 2)
    print(f"[{device.device_id}] Cuộn ngược lại lên đầu trang danh mục '{cat}' (như Ảnh 2)...")
    for _ in range(3):
        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="down")
        device.swipe(sx, sy, ex, ey, dur)
        sleep(random.uniform(1.2, 1.8))
    sleep(random.uniform(2.0, 3.0))
    
    # 10. Bấm nút tìm kiếm ở đầu trang (đọc từ giao diện; không thấy thì bước tìm kiếm tự mở URL)
    if tap_search_button(device):
        print(f"[{device.device_id}] Chạm vào nút tìm kiếm ở đầu trang danh mục...")
    sleep(random.uniform(1.5, 2.5))


def search_and_browse_flow(device, keyword=None, watch_state=None):
    """
    Kịch bản tìm kiếm từ khóa trên Web và duyệt các sản phẩm tìm được.
    """
    keyword = keyword or random.choice(SEARCH_KEYWORDS)
    print(f"[{device.device_id}] Bắt đầu tìm kiếm từ khóa: '{keyword}'")
    
    device.search_keyword(keyword)
    random_delay(DELAYS["after_search"])
    handle_captcha_if_needed(device)
    browse_search_results(device, watch_state)


def browse_search_results(device, watch_state=None):
    """Duyệt danh sách sản phẩm kết quả tìm kiếm với tọa độ UI chính xác 100%."""
    w, h = _get_dim(device)
    
    num_products_to_view = random.randint(
        SESSION_LIMITS["min_products_per_session"],
        SESSION_LIMITS["max_products_per_session"]
    )
    
    viewed = set()
    for idx in range(num_products_to_view):
        print(f"[{device.device_id}] Đang duyệt danh sách (Sản phẩm {idx + 1}/{num_products_to_view})...")
        handle_captcha_if_needed(device)
        if device.is_on_product_page() is True:
            leave_product_page(device)

        # Bấm mở sản phẩm thật sự đang hiển thị (không đoán tọa độ)
        if open_visible_product(device, watch_state, viewed):
            sleep(random.uniform(2.5, 3.5))

        # Cuộn xuống để hiện các sản phẩm tiếp theo
        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="up")
        device.swipe(sx, sy, ex, ey, dur)
        sleep(random.uniform(2.0, 3.0))

    print(f"[{device.device_id}] Đã duyệt xong một nhóm sản phẩm.")


def homepage_feed_flow(device, watch_state=None):
    """Kịch bản lướt dạo khám phá Category Tag trên trang chủ."""
    explore_category_flow(device, category_name="Fashion", watch_state=watch_state)


def warmup_home(device, seconds=3):
    """Mở trang chủ eBay và dừng nhẹ."""
    w, h = _get_dim(device)
    try:
        device.wake_screen()
    except Exception:
        pass
    device.open_home_feed()
    if seconds <= 5:
        print(f"[{device.device_id}] Đã mở trang chủ eBay, sẵn sàng chọn danh mục...", flush=True)
        sleep(seconds)
        return
    end = time.monotonic() + seconds
    swipes = 0
    while time.monotonic() < end:
        device.swipe(*get_natural_swipe_coords(w, h, direction="up"))
        swipes += 1
        sleep(min(random.uniform(5, 10), max(0, end - time.monotonic())))
    for _ in range(swipes + 2):
        sx, sy, ex, ey, dur = get_natural_swipe_coords(w, h, direction="down")
        device.swipe(sx, sy, ex, ey, dur)
        sleep(0.3)


def run_device_session(device, keyword=None, duration_seconds=None, add_watchlist=False, category="Fashion"):
    """Quản lý toàn bộ một phiên làm việc của thiết bị trên eBay Web."""
    token = deadline.set(time.monotonic() + duration_seconds if duration_seconds else None)
    succeeded = False
    keywords = [keyword] if isinstance(keyword, str) else list(keyword or [random.choice(SEARCH_KEYWORDS)])
    unique = []
    seen = set()
    for value in keywords:
        value = value.strip()
        if value and value.casefold() not in seen:
            unique.append(value)
            seen.add(value.casefold())
    watch_state = {"remaining": 1 if add_watchlist else 0}
    try:
        browser_info = getattr(device, "detected_browser", None) or "Default"
        print(f"[{device.device_id}] Bắt đầu phiên eBay Web; Trình duyệt: {browser_info}; Danh mục: {category}; Từ khóa: {unique}")
        
        # 1. Mở trang chủ eBay (chỉ dừng 3s chờ tải trang)
        warmup_home(device, seconds=3)
        
        # 2. Mở danh mục đã chọn, vào một danh mục con và xem sản phẩm
        explore_category_flow(device, category_name=category, watch_state=watch_state)
        
        # 3. Tìm kiếm theo danh sách từ khóa được cung cấp
        first, rest = unique[0], unique[1:]
        random.shuffle(rest)
        for value in [first] + rest:
            search_and_browse_flow(device, value, watch_state)
        
        # 4. Tiếp tục duyệt kết quả nếu còn thời gian phiên
        while duration_seconds is not None:
            browse_search_results(device, watch_state)
        succeeded = True
    except SessionExpired:
        print(f"[{device.device_id}] Đã hết thời gian phiên.")
        succeeded = True
    except Exception as exc:
        print(f"[{device.device_id}] Phiên thất bại: {exc}")
    finally:
        deadline.reset(token)
    return succeeded
