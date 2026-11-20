# Hệ Thống Tự Động Hóa Đa Thiết Bị Android Nuôi Tài Khoản eBay

Dự án Python điều khiển song song nhiều điện thoại Android vật lý cắm vào PC qua giao thức ADB (Android Debug Bridge), được tối ưu hóa với các thuật toán mô phỏng hành vi người dùng thật (chuyển động vuốt cong Bezier, độ trễ ngẫu nhiên, gõ phím tự nhiên).

---

## 1. Yêu Cầu Cài Đặt Ban Đầu

### A. Trên Máy Tính (PC Windows):
1. **Cài đặt Python 3.8+**: Tải từ [python.org](https://www.python.org/).
2. **Cài đặt Android Platform Tools (ADB)**:
   - Tải bộ công cụ ADB từ Google hoặc đảm bảo lệnh `adb` đã được thêm vào biến môi trường `PATH`.
   - Mở Terminal/PowerShell và gõ `adb version` để kiểm tra.

### B. Trên Từng Điện Thoại Android:
1. Mở **Cài đặt (Settings)** -> **Thông tin điện thoại (About Phone)** -> Chạm 7 lần vào **Số bản dựng (Build Number)** để mở khóa *Tùy chọn nhà phát triển (Developer Options)*.
2. Vào **Tùy chọn nhà phát triển** -> Bật:
   - **Gỡ lỗi USB (USB Debugging)**.
   - **Gỡ lỗi USB (Cài đặt bảo mật)** (Nếu dùng Xiaomi / MIUI / ColorOS để cho phép gửi lệnh chạm/gõ phím).
   - Chọn "Luôn cho phép từ máy tính này" khi có thông báo Trust PC xuất hiện trên màn hình điện thoại.
3. **Quản lý Proxy / Môi trường với MiChanger**:
   - Khởi chạy cấu hình Proxy riêng cho từng máy qua app MiChanger trên điện thoại trước khi bắt đầu chạy tool.

---

## 2. Cài Đặt Thư Viện

Mở terminal trong thư mục dự án và cài đặt:

```bash
pip install -r requirements.txt
```

---

## 3. Hướng Dẫn Sử Dụng

### Bước 1: Kiểm tra kết nối 20 điện thoại
Cắm các điện thoại vào Hub USB trên PC, sau đó chạy lệnh:
```bash
adb devices
```
Đảm bảo tất cả các máy đều hiển thị trạng thái `device` (không phải `unauthorized` hay `offline`).

### Bước 2: Khởi chạy Tool tự động hóa

* **Hiện popup nhập từ khóa trên PC, chạy ngay một phiên 15 phút cho các máy**:
  ```bash
  python main.py
  ```

* **Giữ tool mở để chạy lịch ngẫu nhiên 3 phiên mỗi ngày**:
  ```bash
  python main.py --schedule
  ```
  Mặc định 08:00–22:00 theo giờ địa phương của PC, mỗi phiên 15 phút.
  Chỉnh `SCHEDULE` trong `config.py` để đổi khung giờ, số phiên và thời lượng.
  Mỗi ngày được chia thành 3 khoảng; chọn một giờ ngẫu nhiên trong mỗi khoảng,
  có chừa thời gian nhập và chạy để các phiên không chồng nhau với tối đa 25 máy mặc định.
  Lịch và trạng thái lưu trong `schedule_state.json`; lịch hôm nay được giữ khi khởi động lại.
  Thay đổi khung giờ áp dụng khi tạo lịch ngày mới.

  Đến giờ, popup nổi trên PC và phát âm báo, cho nhập danh sách từ khóa tiếng Anh,
  mỗi dòng một từ khóa, tối đa 120 ký tự mỗi dòng. Enter xuống dòng; Ctrl+Enter bắt đầu.
  Nhấn **Bắt đầu** để chạy trên các máy kết nối:
  1. Mở tab Home và lướt xem feed trong 3 phút (tính trong tổng 15 phút).
  2. Cuộn ngược về đầu rồi tìm từ khóa dòng đầu một lần.
  3. Sau khi duyệt một nhóm 3–7 sản phẩm, nếu còn thời gian thì chọn ngẫu nhiên
     từ khóa chưa dùng. Các dòng trùng nhau, không phân biệt hoa thường, được loại bỏ.
  4. Hết từ khóa thì tiếp tục duyệt kết quả hiện tại, không gửi lại tìm kiếm.

  Có checkbox **Thêm tối đa 1 sản phẩm vào Watchlist mỗi máy / phiên** (mặc định bật).
  Tool tìm nút Add to watchlist / Watch this item và xác nhận Watching / Remove from watchlist.
  Sản phẩm đã theo dõi được giữ nguyên; không tìm thấy nút thì ghi `not_found`.
  Nếu đã bấm nhưng chưa xác nhận, ghi `unconfirmed` và không thử thêm nữa trong phiên đó.
  Đồng hồ 15 phút bắt đầu khi worker bắt đầu phiên, không tính thời gian chờ nhập.
  Nhấn **Bỏ qua phiên**, đóng popup hoặc không nhập trong 5 phút sẽ bỏ qua phiên đó.
  Phiên bị lỡ khi PC tắt/ngủ không chạy bù. Do đó mỗi ngày có tối đa 3 phiên theo lịch.
  Giữ PC thức, đăng nhập Windows và tiến trình chạy để thấy popup; chưa tự khởi động cùng Windows.
  Ctrl+C dừng lịch; nếu worker đang chạy, chờ worker hết thời gian phiên.
  Lệnh ADB bị giới hạn theo thời gian còn lại; thao tác về Home cuối phiên có thể thêm tối đa 15 giây.

* **Thử phiên ngắn bốn phút (3 phút đầu lướt, thời gian còn lại tìm kiếm)**:
  ```bash
  python main.py --minutes 4
  ```

ADB được tìm trong PATH, thư mục Platform-Tools đã giải nén trong Downloads hoặc Android SDK mặc định.
Có thể đặt biến môi trường `ADB_PATH` trỏ tới `adb.exe` ở vị trí khác.
Ô tìm kiếm được tìm qua UI Automator; giao diện không hỗ trợ sẽ báo lỗi và dừng phiên.
Phần duyệt sản phẩm vẫn dựa trên tọa độ, chưa xác minh đầy đủ kết quả giao diện.
Chức năng thêm vào giỏ hàng chưa được triển khai.
Phiên dưới 3 phút sẽ hết thời gian trong bước lướt Home, chưa tìm kiếm.
Watchlist hỗ trợ các nhãn tiếng Anh nêu trên; chưa xác nhận trên mọi phiên bản eBay.

* **Chọn trình duyệt trên điện thoại** (mặc định tự chọn theo thứ tự Opera, Chrome…):
  ```bash
  python main.py --browser firefox --minutes 4
  ```
  Hỗ trợ `firefox`, `chrome`, `opera`, `brave`, `samsung` hoặc tên package Android.
  Chọn danh mục xem trước khi tìm kiếm bằng `--category` (mặc định `Fashion`):
  ```bash
  python main.py --browser firefox --category "Home & Garden"
  ```
  Các danh mục: `Fashion`, `Home & Garden`, `Electronics` (khai báo trong `BROWSE_CATEGORIES` ở `config.py`).
  Nên bật **Stay awake** trong Tùy chọn nhà phát triển để màn hình không tắt khi đang chạy.

* **Chạy lặp lại nhiều vòng (Ví dụ: mỗi máy thực hiện 3 phiên duyệt sản phẩm)**:
  ```bash
  python main.py --loops 3
  ```

* **Tùy chỉnh số lượng luồng chạy đồng thời**:
  ```bash
  python main.py --max-workers 20 --loops 2
  ```

### Bước 3: Mối quan hệ giữa ADB và One Changer

Tool này chỉ dùng ADB qua USB để gửi thao tác đến từng điện thoại. Nó không đọc,
đổi hoặc quản lý cấu hình SOCKS/proxy trong One Changer.

Trước khi chạy, hãy cấu hình proxy riêng cho từng điện thoại trong One Changer và
kiểm tra kết nối Internet trên từng máy. ADB đi qua USB, còn lưu lượng của ứng
dụng eBay đi theo cấu hình mạng của chính điện thoại đó. Việc một thiết bị xuất
hiện trong `adb devices` không chứng minh rằng proxy đã hoạt động.

Nên kiểm tra thủ công trên từng máy:

1. One Changer báo thiết bị online và cấu hình proxy đang active.
2. Ứng dụng eBay truy cập được Internet.
3. IP public hiển thị đúng theo cấu hình mạng mong muốn.
4. Không dùng lại thông tin proxy hoặc thông tin đăng nhập giữa các thiết bị.

Tool không tự động đổi proxy, thay đổi thông tin nhận dạng thiết bị hoặc kiểm tra
IP. Chỉ sử dụng trong môi trường kiểm thử và theo điều khoản của nền tảng.

---

## 4. Tùy Chỉnh Kịch Bản (`config.py`)

Bạn có thể chỉnh sửa file `config.py` để tùy biến hành vi theo ý muốn:

* **`SEARCH_KEYWORDS`**: Thêm/bớt các từ khóa tìm kiếm tiếng Anh sát với ngách sản phẩm bạn quan tâm.
* **`DELAYS`**: Điều chỉnh thời gian nghỉ giữa các thao tác (lướt, xem ảnh, đọc đánh giá).
* **`PROBABILITIES`**: Thay đổi tỉ lệ xác suất thực hiện hành vi (tỉ lệ tìm kiếm vs lướt trang chủ, tỉ lệ xem ảnh, tỉ lệ cuộn sâu).
