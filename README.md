# Bãi đỗ xe chung cư

Pi 4 (4GB) là đầu não (2 cam đọc biển số + dashboard), ESP32 làm tay chân (2 servo barie, đầu đọc RFID) qua cáp USB. Không có màn TFT: QR thanh toán hiện trên dashboard.

## Cách vận hành
- **Cư dân**: biển số có trong danh sách. Cam cổng vào/ra đọc được biển là tự mở barie, miễn phí.
- **Khách vãng lai, biển là vé** (`PLATE_AS_TICKET = True`): cam cổng vào đọc biển lạ là tự mở và ghi giờ vào theo biển, không cần thẻ. Cam cổng ra đọc biển đó → dashboard hiện VietQR đã điền sẵn số tiền, trả xong mới mở cổng ra.
- **Thẻ RFID là dự phòng** (cam không đọc được biển): thẻ chưa có trong bãi → mở cổng vào (gắn biển cam vừa đọc nếu có); thẻ đang trong bãi → hiện QR như trên. Quẹt thẻ ngay sau khi xe đã vào bằng biển thì thẻ được gắn vào phiên đó.
- **Đối chiếu biển vào/ra**: biển cam cổng ra đọc khác biển lúc vào (hoặc đọc lệch 1 ký tự) → vé báo đỏ "Biển không khớp", không tự mở cổng (kể cả tiền về qua SePay) cho tới khi bảo vệ xác nhận.
- **Ảnh xe**: mỗi lượt chụp ảnh lúc vào và lúc ra (thư mục `photos/`, giữ `PHOTO_DAYS` ngày), hiện cạnh nhau trên vé thu tiền và tab "Lượt ra".
- **Tính tiền tay**: tab "Xe trong bãi" → "Tính tiền", khi cam cổng ra không đọc được biển và khách không có thẻ.
- Giá: `PRICE_PER_HOUR` đồng/giờ, tròn lên, tối thiểu 1 giờ.
- Chỉ có **một** đầu đọc RFID dùng chung cho cả hai cổng.
- **Giới hạn chỗ khách**: đủ `VISITOR_SLOTS` xe khách trong bãi thì xe khách mới (biển hoặc thẻ) bị từ chối. Cư dân không bị giới hạn.
- **Biển bị chặn** (tab "Biển bị chặn"): cam đọc thấy thì không mở cổng, ghi cảnh báo đỏ; quẹt thẻ kèm biển đó cũng không vào được.
- **Mất thẻ**: tab "Xe trong bãi" → nút "Mất thẻ" ở xe khách: tính tiền gửi + `LOST_CARD_FEE`, hiện QR, trả xong mới mở cổng ra.
- **Tìm xe** (tab "Tìm xe"): gõ biển (cả đuôi số), căn hộ hoặc tên chủ xe → cư dân có đang trong bãi không, các lượt gửi gần nhất.
- **Sửa / hủy**: sửa cư dân (cả biển), sửa lý do chặn biển; xe trong bãi có "Sửa biển" (cam đọc sai) và "Hủy lượt" (bắt buộc lý do, ghi nhật ký, không thu tiền).
- **Cài đặt** (tab "Cài đặt"): giá/giờ, phí mất thẻ, số chỗ khách; lưu trong DB, có hiệu lực ngay (giá trị trong `config.py` chỉ là mặc định).
- **Thống kê**: chọn hôm nay / 7 / 30 ngày: doanh thu, lượt cư dân/khách, thời gian gửi trung bình, tỉ lệ cam đọc được biển, biển không khớp, lượt hủy, cách xác nhận tiền, xe gửi nhiều nhất, theo ngày, theo giờ; xuất CSV (mở được bằng Excel).
- **Đăng nhập**: đặt `DASHBOARD_PASSWORD` trong `config.py` thì phải nhập mật khẩu mới xem cam / mở cổng. Webhook SePay vẫn dùng khóa riêng.

## Cài lên Pi mới
Raspberry Pi OS **64-bit** (Lite là đủ). Từ máy Windows chép thư mục dự án sang Pi (đổi `pi@<ip-pi>`):
```bash
scp -r alpr.py app.py config.py dashboard.html static firmware requirements.txt parking.service setup_pi.sh test_flow.py soak_test.py serial_check.py profile_pi.py pi@<ip-pi>:~/alpr_bienso/
```
Trên Pi:
```bash
cd ~/alpr_bienso && bash setup_pi.sh && sudo reboot
```
Script cài thư viện, tạo `.venv`, tải model, cấp quyền cam/serial và bật service tự chạy khi khởi động.
Muốn giữ dữ liệu cũ thì chép thêm `parking.db` từ Pi cũ. Pi 4 nóng nhanh khi chạy 2 cam: nên có tản nhiệt + quạt (`vcgencmd measure_temp` dưới 75°C là ổn).

## Chạy tay
```bash
cd ~/alpr_bienso && .venv/bin/python app.py
```
Dashboard: `http://<ip-pi>:8000`. Chưa có ESP32/cam vẫn chạy được; dùng các ô "Giả lập" trên dashboard.

Kiểm tra toàn bộ luồng (khi app đang chạy với DB trống, sẽ để lại dữ liệu thử, xóa `parking.db` sau đó):
```bash
.venv/bin/python test_flow.py
```
Chạy thử liên tục (mô phỏng xe ra vào ngẫu nhiên, servo chạy thật, in sức khỏe hệ thống mỗi phút), cũng nên dùng DB trống:
```bash
.venv/bin/python soak_test.py 30
```

Tự chạy khi bật Pi: `setup_pi.sh` đã bật service `parking`. Dừng để chạy tay: `sudo systemctl stop parking`.

Icon **"Địa chỉ bãi xe"** trên desktop của Pi: bấm đúp để xem địa chỉ mở dashboard từ laptop/điện thoại (theo WiFi/dây mạng đang dùng), app có chạy không, có Internet cho SePay không, và nút mở dashboard ngay trên Pi. Cài lại icon: `bash show_ip.sh --install`.

`stream.py` (chỉ xem cam) và `app.py` dùng chung cam và cổng 8000: chỉ chạy một trong hai.

## Cần sửa trong `config.py` trước khi dùng thật
- `BANK_BIN`, `ACCOUNT_NO`: tài khoản nhận tiền.
- `PRICE_PER_HOUR`.
- `CAM_IN`, `CAM_OUT`: cam nào ở cổng nào (`ls /dev/v4l/by-id/`).
- `SEPAY_API_TOKEN`: tự mở cổng khi tiền về (cần Internet). Đăng ký sepay.vn, liên kết đúng tài khoản `ACCOUNT_NO`, tạo token ở my.sepay.vn > Cấu hình Công ty > API Access. Pi tự hỏi SePay mỗi `SEPAY_POLL_S` giây khi có xe chờ trả, không cần địa chỉ public. Đã chạy thật với MB Bank: tiền về đến lúc mở cổng ~40 giây (phần lớn là SePay chờ ngân hàng). Để trống thì bảo vệ bấm "Đã nhận tiền". Google Sheet: bật tích hợp có sẵn trong SePay.
- `SEPAY_API_KEY`: chỉ khi dùng webhook (Pi phải có địa chỉ public).
- Token SePay có toàn quyền tài khoản SePay: không gửi `config.py` cho người khác.

## ESP32
Đấu nối và giao thức nằm ở đầu file `firmware/esp32_gate/esp32_gate.ino`. Nạp bằng Arduino IDE (board "ESP32 Dev Module"), thư viện: MFRC522, ESP32Servo. Cắm ESP32 vào Pi bằng USB là app tự nhận.
Kiểm tra ESP32 + RFID: `python serial_check.py COM5 20` (trên Pi: `/dev/ttyUSB0`) rồi quẹt thẻ, phải thấy `RFID OK` và `CARD ...`.

## Cho AI / dev mới: đọc phần này trước

### Bản đồ file
| File | Vai trò |
|---|---|
| `app.py` | App chính (chạy trên Pi): HTTP server cổng 8000 (`ThreadingHTTPServer`), đọc 2 cam, gọi `alpr.read_plates`, SQLite `parking.db`, nói chuyện ESP32 qua serial, VietQR, SePay. Toàn bộ API + logic cổng nằm ở đây. |
| `alpr.py` | Nhận diện biển số (fast-alpr / ONNX), chuẩn hóa biển VN (`normalize`), `make_alpr`, `read_plates`. Chạy riêng được để thử ảnh/video. |
| `config.py` | Mọi cấu hình. Bí mật (token SePay, mật khẩu) đặt trong `config_local.py` (bị `.gitignore`), file đó ghi đè `config.py`. |
| `dashboard.html` + `static/` | Giao diện web (1 file HTML, font + qrcode.min.js offline). `dashboard.old.html` là bản cũ, không dùng. |
| `firmware/esp32_gate/esp32_gate.ino` | Firmware ESP32: 2 servo barie + RC522. Giao thức serial ghi ở đầu file. |
| `parking.service`, `setup_pi.sh`, `show_ip.sh` | Cài lên Pi: systemd service, script cài, icon desktop hiện IP. |
| `test_flow.py` | Test toàn bộ luồng qua API (không cần phần cứng). |
| `soak_test.py` | Test chạy lâu trên Pi (servo thật). |
| `eval.py`, `bench.py`, `profile_pi.py` | Đo độ chính xác / tốc độ nhận diện trên `dataset_vn/` (150 ảnh val, nhãn YOLO + `labels.csv`). |
| `stream.py`, `snap.py`, `serial_check.py`, `serial_bridge.py` | Công cụ phụ: xem cam, chụp ảnh, kiểm tra ESP32, cầu nối ESP32 cắm ở laptop. |
| `anh_test/` | Ảnh/video mẫu để thử `alpr.py`. |
| `bao_cao/`, `BaoCaoThayVinh.doc` | Báo cáo đồ án + slide + hình (không phải code). |
| `UI_DESIGN_SETUP.md` | Ghi chú cài công cụ thiết kế UI cho Claude Code, không liên quan chạy app. |

### Chạy ngay trên Windows (không cần Pi/cam/ESP32)
```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
$env:PYTHONUTF8 = "1"   # bắt buộc trên Windows: log tiếng Việt, không có thì crash khi chuyển hướng output
.venv\Scripts\python app.py
```
Mở `http://localhost:8000`, dùng các ô "Giả lập" để giả xe vào/ra/quẹt thẻ. Lần đầu chạy tải model ONNX (cần mạng). Không có cam/ESP32 app vẫn chạy, chỉ báo thiếu thiết bị.
Test: xóa `parking.db`, chạy app, rồi ở terminal khác `.venv\Scripts\python test_flow.py`.

### Bí mật & dữ liệu không có trong git
- `config_local.py`: tạo tay, ví dụ `SEPAY_API_TOKEN = "..."`, `DASHBOARD_PASSWORD = "..."`. Thiếu file = chạy không SePay, không mật khẩu.
- `parking.db`, `photos/`: dữ liệu chạy, app tự tạo. `.venv/`: tạo lại bằng lệnh trên.
- Khi chép lên Pi nhớ chép cả `config_local.py` (lệnh `scp` ở trên chưa có nó).

### Quy ước
- Comment, chữ trên UI, README: tiếng Việt. Không thêm thư viện nếu không cần (`requirements.txt` chỉ có 3 gói).
- Sửa xong `app.py`/`dashboard.html` thì chạy `test_flow.py` trên DB trống. Sửa `alpr.py` thì chạy `eval.py` để so độ chính xác.
- Pi: user/thư mục trong `parking.service` được `setup_pi.sh` tự thay; IP Pi trong `copy_key_to_pi.ps1`/`serial_bridge.py` là IP mạng nhà, đổi theo mạng.
