"""
File cấu hình tập trung cho hệ thống tự động hóa AliExpress trên điện thoại Android (Firefox).
Giữ tương thích ngược các hằng số cần thiết cho các module v2.0.0 (U2DeviceWrapper, GUI, Scheduler).
"""

import sys
from pathlib import Path


def get_app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_bundle_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass).resolve()
    return Path(__file__).resolve().parent


BASE_DIR = get_app_dir()
DATA_DIR = BASE_DIR / "data"
RESULTS_DIR = BASE_DIR / "results"

# Kho tài khoản đầu vào & kết quả
MAIL_POOL_FILE = DATA_DIR / "mails.txt"
PHONE_POOL_FILE = DATA_DIR / "phones.txt"
DEVICES_CONFIG_FILE = DATA_DIR / "devices.txt"
ACCOUNTS_CSV_FILE = RESULTS_DIR / "accounts.csv"
ACCOUNTS_DB_FILE = RESULTS_DIR / "accounts.db"

# Trình duyệt mặc định: Firefox
DEFAULT_BROWSER = "org.mozilla.firefox"
SUPPORTED_BROWSERS = [
    "org.mozilla.firefox",
    "org.mozilla.fenix",
    "org.mozilla.firefox_beta",
    "org.mozilla.focus",
    "com.android.chrome",
    "com.chrome.beta",
    "com.opera.browser",
    "com.brave.browser",
    "com.sec.android.app.sbrowser",
]

# AliExpress Web Mobile URLs
ALI_HOME_URL = "https://m.aliexpress.com"
ALI_SEARCH_URL = "https://m.aliexpress.com/wholesale-{slug}.html?SearchText={keyword}"
ALI_ACCOUNT_URL = "https://m.aliexpress.com/account/index.html"
ALI_UPDATE_PASSWORD_URL = "https://www.aliexpress.com/p/account-center/new-update-password.html"
ALI_BIND_EMAIL_URL = "https://www.aliexpress.com/p/account-center/bind-email.html"

ALI_CATEGORIES = {
    "Women's Clothing": "https://m.aliexpress.com/category/100003109/women-clothing.html",
    "Consumer Electronics": "https://m.aliexpress.com/category/44/consumer-electronics.html",
    "Home & Garden": "https://m.aliexpress.com/category/15/home-garden.html",
    "Phones & Accessories": "https://m.aliexpress.com/category/509/cellphones-telecommunications.html",
    "Jewelry & Watches": "https://m.aliexpress.com/category/1509/jewelry-accessories.html",
}

# Tương thích tên hằng số cũ nếu module/test khác tham chiếu
EBAY_WEB_HOME = ALI_HOME_URL
EBAY_SEARCH_URL = ALI_SEARCH_URL
EBAY_CATEGORIES = ALI_CATEGORIES
BROWSE_CATEGORIES = list(ALI_CATEGORIES.keys())

# Từ khóa nhận diện Captcha / Slider Challenge
CAPTCHA_KEYWORDS = [
    "captcha",
    "captcha verification",
    "please slide to verify",
    "please drag the slider to verify",
    "slide to verify",
    "security measure",
    "verify you are human",
    "pardon our interruption",
    "recaptcha",
    "hcaptcha",
    "press and hold",
]

# Lịch chạy tự động
SCHEDULE = {
    "start_hour": 8,
    "end_hour": 22,
    "sessions_per_day": 3,
    "session_minutes": 2,
    "prompt_timeout_seconds": 300,
}

# Thời gian View mặc định trước khi Reg Acc (2 phút)
VIEW_BEFORE_REG_MINUTES = 2.0

SEARCH_KEYWORDS = [
    "wireless earbuds bluetooth",
    "phone case silicone",
    "usb c fast charger cable",
    "smart watch strap band",
    "led desk lamp portable",
    "mechanical keyboard keycaps",
    "laptop stand aluminum",
    "mini portable fan usb",
    "polarized sunglasses men",
    "canvas backpack travel",
    "stainless steel water bottle",
    "kitchen organizer storage",
]

DELAYS = {
    "after_app_launch": (4.0, 7.0),
    "between_swipes": (1.5, 3.5),
    "reading_product": (5.0, 12.0),
    "viewing_photo": (1.5, 3.5),
    "after_search": (4.0, 7.0),
    "between_sessions": (5.0, 12.0),
    "typing_keystroke": (0.06, 0.20),
}

PROBABILITIES = {
    "do_search_flow": 0.70,
    "view_photo_gallery": 0.75,
    "scroll_down_reviews": 0.65,
    "scroll_back_up": 0.45,
    "like_or_cart": 0.85,
}

SESSION_LIMITS = {
    "min_products_per_session": 2,
    "max_products_per_session": 4,
    "min_swipes_per_page": 2,
    "max_swipes_per_page": 5,
}

RESET_CONFIG = {
    "enabled": True,
    "changer_tool": "OneChanger",
    "changer_base_url": "http://localhost:60000",
    "clear_firefox_data": True,
    "enable_wifi": True,
}

OTP_CONFIG = {
    "dongvan_url": "https://tools.dongvanfb.net/api/get_messages_oauth2",
    "aliexpress_sender": "account@notice.aliexpress.com",
    "max_mail_age_seconds": 360,
    "otp_retry_attempts": 6,
    "otp_retry_interval": 10.0,
}

REG_CONFIG = {
    "mode": "email",
    "default_password": "",
    "page_load_timeout": 60,
    "action_timeout": 45,
}

CAPMONSTER_CONFIG = {
    "enabled": True,
    "api_key": "",
    "api_url": "https://api.capmonster.cloud",
    "timeout": 60.0,
}

APP_VERSION = "2.1.7"
UPDATE_CONFIG = {
    "app_version": APP_VERSION,
    "manifest_url": "https://raw.githubusercontent.com/phong-bnb/auto_caiconcac_ali/main/version.json",
}
