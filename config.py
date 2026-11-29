"""Cấu hình bãi đỗ xe. Sửa file này rồi khởi động lại app.py."""

# --- Tài khoản nhận tiền (VietQR) ---
# BIN ngân hàng 6 số, tra tại https://api.vietqr.io/v2/banks (vd Vietcombank 970436, MB 970422, Techcombank 970407)
BANK_BIN = "970422"
ACCOUNT_NO = "0369534064"  # MB Bank, tài khoản nhận tiền (đã liên kết SePay)
PAY_PREFIX = "BX"  # nội dung chuyển khoản = BX<số phiên>, dùng để khớp giao dịch

# --- Giá gửi xe cho khách vãng lai (cư dân miễn phí) ---
PRICE_PER_HOUR = 5000  # đồng / giờ, tính tròn lên, tối thiểu 1 giờ

VISITOR_SLOTS = 40  # số chỗ dành cho khách vãng lai; đầy thì quẹt thẻ vào bị từ chối (cư dân không bị giới hạn)
LOST_CARD_FEE = 50000  # đồng: phí phạt mất thẻ, cộng vào tiền gửi xe

# --- Đăng nhập dashboard ---
# Để trống = không cần đăng nhập (chỉ nên dùng khi thử nghiệm). Đổi mật khẩu thì mọi phiên đăng nhập cũ hết hạn.
DASHBOARD_PASSWORD = ""

# --- Tự biết tiền về qua SePay (sepay.vn), cần Internet ---
# SePay phải liên kết ĐÚNG tài khoản ACCOUNT_NO ở trên. Có 2 cách, dùng 1 hoặc cả 2:
# 1) Pi tự hỏi SePay (không cần địa chỉ public): tạo token ở my.sepay.vn > Cấu hình Công ty > API Access, dán vào đây.
#    Pi chỉ hỏi khi có xe đang chờ trả tiền, SEPAY_POLL_S giây/lần (SePay giới hạn 3 lần/giây).
SEPAY_API_TOKEN = ""  # đặt token thật trong config_local.py (không đưa lên git)
SEPAY_POLL_S = 4
SEPAY_API_URL = "https://userapi.sepay.vn"  # token tạo ở chế độ Test thì dùng https://userapi-sandbox.sepay.vn
# 2) Webhook (Pi phải có địa chỉ public): webhook SePay trỏ tới http://<địa-chỉ-public>/api/sepay, xác thực "API Key".
SEPAY_API_KEY = ""
# Để trống cả hai = bảo vệ bấm "Đã nhận tiền" trên dashboard.
# Google Sheet SePay tự ghi giao dịch vào (tích hợp bật trên my.sepay.vn); để trống = ẩn nút trên dashboard
GOOGLE_SHEET_URL = ""  # link thật đặt trong config_local.py

# --- Phần cứng ---
# Cam theo tên cố định (ls /dev/v4l/by-id/). Số /dev/videoN đổi khi cắm lại nên không dùng.
CAM_IN = "/dev/v4l/by-id/usb-Generic_HD_camera-video-index0"
CAM_OUT = "/dev/v4l/by-id/usb-Chicony_Electronics_Co._Ltd._TOSHIBA_Web_Camera_-_HD_0x0001-video-index0"
CAM_FPS = 10  # khung/giây lấy từ mỗi cam để xem trực tiếp. Nhận diện chạy nhanh hết mức CPU cho phép trên khung mới nhất
ALPR_THREADS = 4  # số nhân CPU cho model nhận diện (dùng chung 2 cam). Pi 4 có 4 nhân
MOTION_THRESHOLD = 6  # độ khác trung bình (0-255) giữa 2 ảnh cách 0,5 giây để coi là có xe. Cam rung/nhiễu báo động giả thì tăng lên

# Cổng serial của ESP32. "auto" = tự tìm chip USB-serial phổ biến của ESP32 trong /dev/serial/by-id/
SERIAL_PORT = "auto"

PLATE_COOLDOWN = 30  # giây: cùng biển ở cùng cổng không mở lại trong khoảng này
VISITOR_PLATE_MAX_AGE = 30  # giây: biển đọc ở cổng vào được gắn cho thẻ quẹt trong khoảng này

# Biển là vé: khách lạ vào/ra chỉ bằng biển số, không cần quẹt thẻ (thẻ RFID là dự phòng khi cam không đọc được biển).
# False = như cũ: khách lạ phải quẹt thẻ mới vào được.
PLATE_AS_TICKET = True
PHOTO_DAYS = 30  # giữ ảnh xe lúc vào/ra (thư mục photos/) bao nhiêu ngày

# Bí mật / giá trị riêng từng máy (token SePay, mật khẩu...) đặt trong config_local.py, file này bị .gitignore.
# Mọi biến trong config_local.py ghi đè giá trị ở trên.
try:
    from config_local import *  # noqa: F401,F403
except ImportError:
    pass
