# Hướng dẫn chạy thử

## 1. Cài đặt (một lần)
1. **Python 3.8+**: https://www.python.org/downloads/ — khi cài nhớ tick **"Add python.exe to PATH"**.
   Không cần cài thêm thư viện nào.
2. **ADB (Platform-Tools)**: tải "SDK Platform-Tools for Windows" của Google,
   giải nén vào thư mục `Downloads` (để có `Downloads\platform-tools-latest-windows\platform-tools\adb.exe`),
   hoặc đặt biến môi trường `ADB_PATH` trỏ tới `adb.exe`.
3. **Điện thoại Android**:
   - Bật Tùy chọn nhà phát triển (chạm 7 lần vào Số hiệu bản tạo) → bật **Gỡ lỗi USB**.
   - Bật **Không khóa màn hình / Stay awake** để màn hình không tắt khi đang sạc.
   - Cài **Firefox**.
   - Cắm USB, mở khóa máy, bấm **Luôn cho phép từ máy tính này** khi được hỏi.

## 2. Chạy
1. Giải nén gói vào thư mục bất kỳ.
2. Bấm đúp `run.bat` (hoặc chạy `create_shortcut.vbs` để tạo shortcut ngoài Desktop).
3. Chọn **4** để kiểm tra điện thoại hiện trạng thái `device` (không phải `unauthorized`).
4. Chọn **3** để chạy thử phiên 4 phút: popup hiện trên PC → nhập từ khóa tiếng Anh,
   mỗi dòng một từ → bấm **Bắt đầu**.

Muốn đổi trình duyệt hoặc danh mục: mở `run.bat` bằng Notepad, sửa dòng
`set "BROWSER=firefox"` hoặc `set "CATEGORY=Fashion"` (`Fashion`, `Home & Garden`, `Electronics`).

## 3. Gửi lại khi báo lỗi
- Ảnh chụp cửa sổ đen (log) lúc lỗi.
- Hãng / mẫu điện thoại và trình duyệt đang dùng.
- Ảnh chụp màn hình điện thoại tại thời điểm tool bấm sai (nếu có).

Đã kiểm tra trên: Samsung SM-S731B + Firefox, màn hình 1440x2960.
