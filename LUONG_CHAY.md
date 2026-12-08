# Luồng Chạy Hệ Thống — eBay Phone Automation

Tài liệu mô tả chi tiết luồng hoạt động của dự án `ebay_phone_automation` dựa trên mã nguồn hiện tại (`app_gui.py`, `main.py`, `core/gui_app.py`, `core/scenarios.py`, `core/scheduler.py`, `core/input_pool.py`, `core/database.py`, `core/runtime_paths.py`).

---

## 1. Tổng Quan Kiến Trúc & Điểm Khởi Chạy

Ứng dụng có 2 cách chạy chính:

1. **Giao diện Desktop 3 Tab (khuyên dùng / bản `.exe`):**
   - File nguồn: `app_gui.py` → gọi `core.gui_app.launch_gui()`
   - File đóng gói: `dist/EbayPhoneAutomation.exe`
   - Cũng có thể mở từ CLI bằng lệnh: `python main.py --gui`
2. **Chạy dòng lệnh (CLI / Scheduler không mở giao diện chính):**
   - File nguồn: `main.py`
   - Hỗ trợ `--loops`, `--schedule`, `--minutes`, `--max-workers`, `--category`, `--browser`.
   - Dùng `single_instance()` tạo khóa `scheduler.lock` để tránh chạy trùng 2 tiến trình `main.py` cùng lúc.

---

## 2. Sơ Đồ Luồng Chạy Tổng Thể (Chế Độ GUI)

```mermaid
flowchart TD
    A["Mở app_gui.py / EbayPhoneAutomation.exe"] --> B["setup_bundled_environment() + nạp config.json + mở ebay_automation.db"]
    B --> C["Hiển thị 3 Tab UI & tự động quét ADB (scan_devices)"]
    C --> D["Người dùng cấu hình máy (Tab 1), Kịch bản & Hàng đợi (Tab 2), Acc/DB (Tab 3)"]
    D --> E["Bấm 'Bắt Đầu Chạy' (start_workers)"]
    E --> F{"Kiểm tra chọn máy & chế độ chạy"}
    F -->|Chưa chọn máy / thiếu Link| D
    F -->|Show device bật| G["Mở scrcpy cho từng máy được chọn"]
    F -->|Chế độ 1 hoặc 2| H["Tạo luồng Worker-serial song song cho từng máy"]
    F -->|Chế độ 3: Scheduler| I["Tạo SchedulerMaster -> chia slot ngẫu nhiên vào schedule_state.json"]
    I -->|Tới giờ mỗi slot| H
    H --> J["_run_single_device_worker: Lấy Acc DB/Pool -> Change IP (nếu bật) -> Check Public IP"]
    J -->|Dry-Run bật| K["Mô phỏng nhanh -> ghi log_session -> Hoàn thành"]
    J -->|Chạy thật| L{"Phân nhánh kịch bản"}
    L -->|organic_keyword| M["run_device_session: Home -> Category -> Search 3 từ khóa -> Browse hết giờ"]
    L -->|view_links| N["run_view_links_session: Reset browser -> Mở từng link -> Vuốt ảnh/Cuộn -> Watchlist/Cart"]
    M --> O["Ghi lịch sử vào SQLite + cập nhật UI"]
    N --> O
```

---

## 3. Luồng Khởi Tạo Giao Diện (`EbayAutomationApp`)

Khi `app_gui.py` khởi chạy `EbayAutomationApp` trong `core/gui_app.py`:

1. **Nạp môi trường & đường dẫn (`core/runtime_paths.py`):**
   - Xác định `app_dir` (thư mục chứa `.exe` nếu đang đóng gói, hoặc thư mục gốc dự án nếu chạy Python).
   - `setup_bundled_environment()` tự tìm thư mục `Resources/` (cạnh `.exe`, trong `_MEIPASS`, hoặc `%LOCALAPPDATA%\AutoPhone\Resources`) để nhận `adb.exe`, `scrcpy.exe`, và icon.
2. **Khởi tạo dữ liệu & cấu hình:**
   - Mở hoặc tạo SQLite database tại `ebay_automation.db` (`EbayDatabase` trong `core/database.py`).
   - Đọc `config.json` (nếu có) để khôi phục cấu hình máy, thông số kịch bản và nội dung 4 hàng đợi.
3. **Dựng 3 Tab giao diện:**
   - **Tab 1 — `1. Điều Khiển Thiết Bị (20 Máy)`:** Quét thiết bị ADB (`scan_devices`), chọn/bỏ chọn máy, cấu hình `Changer`, `Browser`, `Proxy`, `Change IP Link`, nút bật/tắt `Show device (scrcpy)`, chọn **Chế độ chạy**, `▶ Bắt Đầu Chạy`, `■ Dừng Tất Cả`, và khung **Real-time Logs**.
   - **Tab 2 — `2. Cấu Hình Kịch Bản & Hàng Đợi`:**
     - Khung **Nuôi Acc Tự Nhiên & Lịch Tự Động**: Thời lượng phiên, Danh mục (`Fashion`, `Home & Garden`, `Electronics`), Tốc độ gõ phím, Thêm Watchlist (1 SP/phiên), Lịch ngày (giờ bắt đầu–kết thúc, số phiên/ngày), tùy chọn gọi Change IP Link trước khi chạy.
     - Khung **View theo Link + Add to Cart**: Reset trình duyệt, Xáo trộn thứ tự link, Lặp tới khi bấm Dừng, Vuốt ảnh, Cuộn xem, Dừng xem SP (s), Tỉ lệ Add Cart (%), Tỉ lệ Watchlist (%), Nhãn nút Cart.
     - **4 ô Hàng đợi (`MultiQueuePool`):** Từ khóa tìm kiếm, Link sản phẩm, Email, SĐT (tự lọc dòng rỗng và lọc trùng).
   - **Tab 3 — `3. Quản Lý 20 Acc & Database`:**
     - `Hồ Sơ 20 Acc eBay`: Lưu `serial`, `device_name`, `ebay_username`, `email`, `phone`, `password`, `changer_tool`, `browser_package`, `proxy`, `change_ip_link`, `account_status`, thống kê phiên. Hỗ trợ đồng bộ từ danh sách máy và nhập hàng loạt từ `.txt` (`email|password|phone|ebay_user` hoặc `serial|email|password|phone`).
     - `Lịch Sử Phiên Chạy`: Lưu kết quả từng phiên, hỗ trợ lọc, xuất CSV và đẩy lại các mục fail về hàng đợi.

---

## 4. Luồng Khi Bấm `▶ Bắt Đầu Chạy` (`start_workers`)

1. Đồng bộ toàn bộ thông số đang nhập trên từng dòng thiết bị ở Tab 1 vào bộ nhớ.
2. Kiểm tra danh sách thiết bị đã tích chọn (`selected_serials`). Nếu chưa chọn máy nào → báo cảnh báo và dừng.
3. Làm sạch 4 danh sách ở Tab 2 (`keywords`, `links`, `emails`, `phones`) và khởi tạo `MultiQueuePool` (`self.active_pool`) an toàn đa luồng.
4. Xác định chế độ chạy theo lựa chọn ở Tab 1:
   - `view_links` (*View theo danh sách Link + Add to Cart*): bắt buộc có ít nhất 1 link trong hàng đợi `links`.
   - `scheduler` (*Chạy theo Lịch tự động*): chạy qua `SchedulerMaster`.
   - `organic_keyword` (*Nuôi acc tự nhiên*): nếu hàng đợi `keywords` trống sẽ tự lấy danh sách mặc định `SEARCH_KEYWORDS` trong `config.py`.
5. Lưu nhanh `config.json`. Nếu bật `Show device`, tự mở cửa sổ `scrcpy` cho từng máy được chọn.
6. Khởi chạy luồng:
   - **Chế độ `organic_keyword` / `view_links`:** mở mỗi máy 1 thread riêng (`Worker-<serial>`) chạy song song `_run_single_device_worker`.
   - **Chế độ `scheduler`:** mở 1 thread `SchedulerMaster` gọi `run_scheduler()` (`core/scheduler.py`). Hàm này chia đều khung giờ `start_hour` → `end_hour` thành `sessions_per_day` mốc ngẫu nhiên, lưu vào `schedule_state.json` (slot nào đã quá hạn sẽ đánh dấu `missed`, không chạy bù). Tới đúng giờ mỗi slot, `SchedulerMaster` đồng loạt kích hoạt các thread `_run_single_device_worker` chạy chế độ `organic_keyword`.

---

## 5. Luồng Thực Thi Trên Từng Thiết Bị (`_run_single_device_worker`)

Mỗi luồng thiết bị thực hiện lần lượt các bước:

1. **Lấy cấu hình & tài khoản:**
   - Đọc `device_name`, `browser_package`, `change_ip_link` của `serial`.
   - Tra cứu tài khoản gắn với `serial` trong SQLite (`db.get_account_by_serial(serial)`). Nếu thiếu `email` hoặc `phone`, tự rút 1 mục từ `active_pool.acquire("emails" / "phones")`.
2. **Đổi IP & Kiểm tra mạng (nếu cấu hình):**
   - Nếu bật *Tự gọi Change IP Link* và có link → gọi `trigger_change_ip_link()`, chờ 2 giây.
   - Nếu không phải `Dry-Run` → gọi `get_device_public_ip_location(serial)` để lấy IP công khai và quốc gia hiện tại, ghi log lên giao diện.
3. **Nếu bật `Dry-Run (mô phỏng)`:**
   - Chờ ngắn 0.3–0.8s, ghi 1 bản ghi mẫu vào `Lịch Sử Phiên Chạy` với `status="success"` và kết thúc.
4. **Nếu chạy thật trên điện thoại:**
   - Khởi tạo `U2DeviceWrapper` (ưu tiên điều khiển qua `uiautomator2`, tự fallback sang ADB khi cần; áp dụng tốc độ gõ `typing_delay_min_ms` – `typing_delay_max_ms`).
   - Tính thời lượng phiên: `duration_sec = max(60, session_minutes * 60)`.

### Nhánh A: Chế độ Nuôi acc tự nhiên (`run_device_session` trong `core/scenarios.py`)
1. Đặt đồng hồ đếm ngược phiên (`deadline`). Khi hết giờ sẽ ném `SessionExpired` để dừng phiên đúng hạn.
2. `warmup_home(device, seconds=3)`: mở trang chủ eBay và chờ tải trang.
3. `explore_category_flow(device, category_name, watch_state)`: mở danh mục đã chọn (`Fashion`, `Home & Garden`, hoặc `Electronics`), chọn một danh mục con và xem sản phẩm.
4. `search_and_browse_flow(device, keyword, watch_state)`: lấy tối đa 3 từ khóa ngẫu nhiên từ hàng đợi `keywords` (từ khóa đầu giữ nguyên, các từ khóa sau xáo trộn), lần lượt tìm kiếm và lướt xem sản phẩm.
5. `browse_search_results(device, watch_state)`: nếu vẫn còn thời gian phiên thì tiếp tục cuộn và xem kết quả; nếu bật *Thêm Watchlist* thì mỗi phiên tối đa bấm Watchlist 1 sản phẩm.

### Nhánh B: Chế độ View theo Link + Add to Cart (`run_view_links_session` trong `core/scenarios.py`)
1. Bật sáng màn hình (`wake_screen()`). Nếu bật `reset_browser` → đóng trình duyệt và xóa dữ liệu (`close_browser(clear_data=True)`).
2. Bắt đầu vòng lặp duyệt danh sách `links` (nếu bật `shuffle_links` thì mỗi máy tự xáo trộn thứ tự link riêng):
   - Mở từng URL bằng `device.launch_url(url)` và chờ load.
   - Kiểm tra Captcha (`handle_captcha_if_needed`). Nếu gặp Captcha chưa xử lý được → dừng nhánh này và trả `status="captcha"`.
   - Vuốt ngang xem album ảnh sản phẩm `image_swipes` lần.
   - Cuộn xuống đọc mô tả `scroll_steps` lần.
   - Dừng xem sản phẩm khoảng `dwell_seconds` giây (±20% ngẫu nhiên).
   - Quay số theo `add_watchlist_rate` (%) → nếu trúng thì bấm Watchlist (`device.add_to_watchlist()`).
   - Quay số theo `add_cart_rate` (%) → nếu trúng thì bấm Add to Cart (`device.add_to_cart(cart_labels)`).
   - Cộng `viewed += 1`.
3. Hết một vòng danh sách link:
   - Nếu không bật `loop_forever` → kết thúc.
   - Nếu bật `loop_forever` → (tùy chọn) reset trình duyệt rồi lặp vòng mới cho tới khi người dùng bấm `■ Dừng Tất Cả` hoặc hết thời lượng phiên.

5. **Kết thúc & Ghi nhận:**
   - Ghi toàn bộ thống kê (`products_viewed`, `watchlist_added`, `cart_added`, `captcha_hit`, `public_ip`, `country`, `status`, `notes`) vào SQLite qua `db.log_session(...)`.
   - Cập nhật số phiên chạy của acc (`db.bump_account_session`), làm mới bảng ở Tab 3 và cập nhật trạng thái máy trên Tab 1.

---

## 6. Sơ Đồ Thành Phần File Mã Nguồn

| Thành phần | Vai trò |
| :--- | :--- |
| `app_gui.py` | Điểm khởi chạy giao diện Desktop 3 Tab (cũng là file đầu vào build `EbayPhoneAutomation.exe`) |
| `main.py` | Điểm khởi chạy CLI (`--loops`, `--schedule`, `--gui`) và khóa `scheduler.lock` |
| `config.py` | Danh mục eBay, từ khóa mặc định, cấu hình trình duyệt, tham số delay & lịch |
| `core/gui_app.py` | Toàn bộ giao diện 3 Tab, quản lý worker đa luồng, đồng bộ UI queue |
| `core/scenarios.py` | Kịch bản `run_device_session` (nuôi tự nhiên) và `run_view_links_session` (view link + cart) |
| `core/u2_driver.py` | Điều khiển thiết bị qua `uiautomator2` + ADB, thao tác trình duyệt, Add to Cart, Watchlist |
| `core/adb_manager.py` | Quét thiết bị ADB, lệnh ADB cơ bản, lấy IP/quốc gia, Change IP Link |
| `core/human_motion.py` | Sinh tọa độ vuốt/cuộn và tốc độ thao tác tự nhiên |
| `core/captcha_handler.py` | Phát hiện trang Captcha / Security Challenge và chuyển cảnh báo xử lý |
| `core/input_pool.py` | Hàng đợi `MultiQueuePool` thread-safe cho `keywords`, `links`, `emails`, `phones` |
| `core/database.py` & `core/db_panel.py` | SQLite (`ebay_automation.db`) lưu 20 acc + lịch sử phiên, bảng UI + xuất CSV |
| `core/scheduler.py` | Bộ chia lịch chạy ngẫu nhiên theo ngày (`schedule_state.json`) |
| `core/scrcpy_monitor.py` | Quản lý mở/đóng/sắp xếp cửa sổ `scrcpy` theo từng máy |
| `core/runtime_paths.py` | Tự tìm `Resources/` (`adb.exe`, `scrcpy.exe`, icon) cho cả bản script và `.exe` |
