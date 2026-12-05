# Hướng dẫn chạy thử AliExpress (Firefox + View 2p + Reg Acc)

## 1. Cài đặt (một lần)
1. **Python 3.10+**: https://www.python.org/downloads/ (tick **"Add python.exe to PATH"**).
2. Cài thư viện trong thư mục dự án:
   ```bat
   pip install -r requirements.txt
   ```
3. **ADB (Platform-Tools)**: giải nén vào `Downloads\platform-tools-latest-windows\platform-tools\adb.exe` hoặc đặt biến môi trường `ADB_PATH`.
4. **Trên điện thoại Android**:
   - Bật **Gỡ lỗi USB (USB Debugging)** và **Stay awake** (Không tắt màn hình khi sạc).
   - Cài **Firefox** (`org.mozilla.firefox`).
   - Nếu dùng đổi IP/info máy tự động: mở **OneChanger** hoặc **MiChanger** lắng nghe ở `http://localhost:9999`.

## 2. Nạp kho Mail & Phone
1. Mở hoặc tạo `data\mails.txt`, dán mỗi dòng 1 mail dạng:
   `email@hotmail.com|password|refresh_token|client_id`
2. Mở hoặc tạo `data\phones.txt`, dán mỗi dòng 1 số dự phòng dạng:
   `6674361332|https://sms222.us?token=...`
3. *(Tùy chọn)* Nếu có proxy riêng cho từng máy, tạo `data\devices.txt`:
   `serial|OneChanger|host:port:user:pass|change_ip_link`

## 3. Chạy
1. Bấm đúp `run.bat`.
2. Chọn **5** để kiểm tra máy Android (`device`) và số lượng Mail/Phone đã nạp.
3. Chọn **1** (hiện popup chọn từ khóa) hoặc **2** (tự động chạy liên tục đến khi hết `mails.txt`).
4. Xem kết quả tài khoản tạo được trong `results\accounts.csv` và `results\accounts.db`.
