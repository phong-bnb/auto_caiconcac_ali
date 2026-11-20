"""
File cấu hình tập trung cho toàn bộ hệ thống tự động hóa điện thoại eBay.
Bao gồm:
- Danh sách từ khóa tìm kiếm ngẫu nhiên theo chủ đề.
- Các thông số độ trễ (delay), thời gian xem sản phẩm.
- Tỉ lệ xác suất thực hiện các hành vi người dùng.
- Tọa độ mặc định và kích thước màn hình phổ biến.
"""

# Cấu hình Web Browser & URLs
SUPPORTED_BROWSERS = [
    "com.opera.browser",
    "com.android.chrome",
    "com.chrome.beta",
    "com.brave.browser",
    "org.mozilla.firefox",
    "com.sec.android.app.sbrowser"
]
EBAY_WEB_HOME = "https://www.ebay.com"
EBAY_SEARCH_URL = "https://www.ebay.com/sch/i.html?_nkw={keyword}"

# Danh mục Category Tags trên trang chủ eBay (loại trừ eBay Live)
EBAY_CATEGORIES = {
    "Fashion": "https://www.ebay.com/d/fashion",
    "Electronics": "https://www.ebay.com/b/Electronics/bn_7000259124",
    "Collectibles": "https://www.ebay.com/b/Collectibles-Art/bn_7000259855",
    "Home & Garden": "https://www.ebay.com/b/Home-Garden/11700/bn_1853126",
    "Motors": "https://www.ebay.com/b/Auto-Parts-and-Vehicles/6000/bn_1865334",
    "Watches": "https://www.ebay.com/b/Wristwatches/31387/bn_2408451",
    "Sneakers": "https://www.ebay.com/b/Sneakers/bn_7000259856"
}

# Danh mục có thể chọn bằng --category (đã kiểm tra trên điện thoại với Firefox)
BROWSE_CATEGORIES = ["Fashion", "Home & Garden", "Electronics"]

# Từ khóa nhận diện trang Captcha / Security Challenge
CAPTCHA_KEYWORDS = [
    "captcha",
    "security measure",
    "verify you are human",
    "please verify",
    "pardon our interruption",
    "robot",
    "recaptcha",
    "hcaptcha",
    "press and hold",
    "challenge",
    "access denied"
]

# Package của ứng dụng eBay trên Android (nếu có sử dụng)
EBAY_PACKAGE = "com.ebay.mobile"
EBAY_ACTIVITY = "com.ebay.mobile.activities.MainActivity"

# Lịch theo giờ địa phương của PC; 3 phiên không chồng nhau mỗi ngày.
SCHEDULE = {
    "start_hour": 8,
    "end_hour": 22,
    "sessions_per_day": 3,
    "session_minutes": 15,
    "prompt_timeout_seconds": 300,
}

# Danh sách từ khóa tìm kiếm tự nhiên để nuôi tài khoản (có thể mở rộng tùy ý)
SEARCH_KEYWORDS = [
    # Đồ điện tử / Phụ kiện
    "wireless mechanical keyboard",
    "bluetooth noise cancelling headphones",
    "iphone 15 pro max case leather",
    "usb c hub multi port adapter",
    "smart watch fitness tracker waterproof",
    "portable power bank 20000mah fast charge",
    "gaming mouse rgb ergonomic",
    "led desk lamp with wireless charger",
    "vintage mechanical watch men",
    "4k action camera waterproof",
    
    # Thời trang / Đồ thể thao
    "running shoes lightweight breathable",
    "vintage leather jacket men brown",
    "cotton hoodie oversized streetwear",
    "sunglasses polarized uv400 vintage",
    "canvas backpack waterproof travel",
    
    # Gia dụng & Sưu tầm
    "coffee bean grinder manual stainless steel",
    "smart led bulb rgb wifi",
    "vintage vinyl record player turntable",
    "air purifier for bedroom hepa filter",
    "stainless steel water bottle insulated"
]

# Cấu hình thời gian trễ (đơn vị: giây) để tạo hành vi ngẫu nhiên
DELAYS = {
    "after_app_launch": (5.0, 9.0),      # Chờ sau khi mở app
    "between_swipes": (1.8, 4.5),        # Nghỉ giữa các lần vuốt màn hình
    "reading_product": (8.0, 20.0),      # Thời gian đọc chi tiết 1 sản phẩm
    "viewing_photo": (2.0, 5.0),         # Thời gian xem 1 ảnh trong album
    "after_search": (4.0, 7.5),          # Chờ sau khi gõ từ khóa tìm kiếm
    "between_sessions": (10.0, 30.0),    # Nghỉ giữa các phiên duyệt
    "typing_keystroke": (0.08, 0.28)     # Trễ giữa mỗi ký tự khi gõ phím
}

# Tỉ lệ xác suất hành vi (Probability 0.0 - 1.0)
PROBABILITIES = {
    "do_search_flow": 0.65,         # 65% lượt là tìm kiếm từ khóa, 35% là lướt dạo trang chủ
    "view_photo_gallery": 0.70,     # 70% khi vào sản phẩm sẽ vuốt xem thêm ảnh
    "scroll_down_reviews": 0.60,    # 60% sẽ cuộn sâu xuống xem phần mô tả/review
    "scroll_back_up": 0.40,         # 40% sẽ cuộn ngược lên đầu trang
    "tap_random_related": 0.35,     # 35% sẽ bấm tiếp vào một sản phẩm gợi ý liên quan
}

# Giới hạn số lượng hành động trong 1 chu kỳ chạy của 1 máy
SESSION_LIMITS = {
    "min_products_per_session": 3,
    "max_products_per_session": 7,
    "min_swipes_per_page": 2,
    "max_swipes_per_page": 6
}
