# Hệ Thống Tự Động Hóa AliExpress Trên Android (Firefox + View 2 Phút + Reg Acc)

Dự án Python điều khiển song song nhiều điện thoại Android qua ADB và `uiautomator2` trên trình duyệt **Firefox** (`org.mozilla.firefox`):
1. **Reset thiết bị**: gọi API `OneChanger` / `MiChanger` (`http://localhost:9999`), bật Wi-Fi và `pm clear org.mozilla.firefox`.
2. **View AliExpress 2 phút**: mở `m.aliexpress.com`, lướt xem trang chủ / tìm kiếm sản phẩm theo từ khóa, vào chi tiết sản phẩm (`/item/`), vuốt xem ảnh, cuộn đọc mô tả và **bấm Thích (Wishlist) hoặc Thêm vào giỏ hàng (Add to Cart)**.
3. **Reg Acc tự động**: lấy tài khoản từ kho [data/mails.txt](data/mails.txt) (`email|pass|refresh_token|client_id`, lấy mã OTP qua API `dongvanfb.net`) và kho SĐT dự phòng [data/phones.txt](data/phones.txt) (`sdt|https://sms222.us?token=...`), lưu kết quả ra `results/accounts.csv` và `results/accounts.db`.

---

## 1. Cài Đặt Thư Viện

```bash
pip install -r requirements.txt
```

Thư viện gồm: `requests>=2.31.0` và `uiautomator2>=3.2.0`.

---

## 2. Chuẩn Bị Kho Tài Khoản & Thiết Bị

Tạo / điền dữ liệu vào thư mục `data/` (mỗi dòng 1 mục):
- **`data/mails.txt`**: `email@hotmail.com|password|refresh_token|client_id`
- **`data/phones.txt`**: `6674361332|https://sms222.us?token=xxxxxxxx` (SĐT dự phòng khi AliExpress yêu cầu xác minh SMS; chỉ bị trừ khỏi kho khi thực sự dùng đến).
- **`data/devices.txt`** *(tùy chọn)*: `serial|OneChanger|host:port:user:pass|change_ip_link`

Kết quả reg được tự động lưu vào `results/accounts.csv` và `results/accounts.db`.

---

## 3. Khởi Chạy Nhanh

Chạy [run.bat](run.bat) hoặc gọi trực tiếp qua Python:

```bash
# Chạy 1 lượt: Reset -> View AliExpress 2 phút (Thích/Add Cart) -> Reg Acc bằng kho Mail/Phone
python main.py --minutes 2 --browser firefox

# Chạy liên tục tự động không cần nhập popup từ khóa
python main.py --minutes 2 --no-prompt --loops 999 --browser firefox

# Chỉ view 2 phút, bỏ qua bước reset và không reg acc
python main.py --minutes 2 --view-only --no-reset --browser firefox
```
