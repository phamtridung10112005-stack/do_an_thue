#!/usr/bin/env bash
# Cài bãi xe lên Pi mới (Raspberry Pi OS 64-bit, Bookworm trở lên). Chạy trong thư mục dự án:
#   cd ~/alpr_bienso && bash setup_pi.sh
# Chạy lại nhiều lần không sao.
set -euo pipefail
cd "$(dirname "$0")"
DIR="$PWD"

[ "$(uname -m)" = aarch64 ] || { echo "Cần Raspberry Pi OS 64-bit (onnxruntime không có bản 32-bit)."; exit 1; }

sudo apt-get update
# libgl1/libglib2.0-0: opencv-python cần, bản Lite không có sẵn
sudo apt-get install -y python3-venv python3-pip libgl1 libglib2.0-0 v4l-utils

[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

# quyền đọc cam (video) và ESP32 qua USB serial (dialout); có hiệu lực sau khi đăng nhập lại / khởi động lại
sudo usermod -aG video,dialout "$USER"

# tải trước model ONNX (lần đầu cần mạng), kiểm tra luôn import
.venv/bin/python -c "from alpr import make_alpr; make_alpr(); print('Model ALPR OK')"

# service chạy dưới user hiện tại, thư mục hiện tại
sed -e "s|^User=.*|User=$USER|" \
    -e "s|^WorkingDirectory=.*|WorkingDirectory=$DIR|" \
    -e "s|^ExecStart=.*|ExecStart=$DIR/.venv/bin/python app.py|" \
    parking.service | sudo tee /etc/systemd/system/parking.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable parking

echo
echo "Cam đang cắm (điền CAM_IN / CAM_OUT trong config.py nếu khác):"
ls /dev/v4l/by-id/ 2>/dev/null | grep index0 || echo "  (chưa thấy cam nào)"
echo "ESP32:"
ls /dev/serial/by-id/ 2>/dev/null || echo "  (chưa thấy ESP32)"
echo
echo "Xong. Khởi động lại Pi (sudo reboot) để quyền video/dialout có hiệu lực; app tự chạy ở http://$(hostname -I | awk '{print $1}'):8000"
echo "Xem log: journalctl -u parking -f"
