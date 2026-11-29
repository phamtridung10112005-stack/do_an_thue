"""Xem trực tiếp các cam + nhận diện biển số qua trình duyệt: python stream.py  -> http://<ip-pi>:8000

Không tham số = mọi cam USB; hoặc chỉ định: python stream.py 0 /dev/video3

shortcut: không có mật khẩu, ai cùng mạng LAN cũng xem được; chỉ bật khi cần kiểm tra cam.
"""
import glob
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

from alpr import make_alpr, normalize, open_cam

latest = {}  # số cam -> bytes JPEG mới nhất


def capture(idx, src):
    cap = open_cam(src)
    alpr = make_alpr()
    while True:
        ok, frame = cap.read()
        if not ok:
            # cam USB bị rút/ngắt: mở lại, nếu không luồng sẽ đứng hình mãi
            cap.release()
            time.sleep(1)
            cap = open_cam(src)
            continue
        t = time.time()
        for r in alpr.predict(frame):
            b = r.detection.bounding_box
            raw = r.ocr.text if r.ocr else ""
            plate = normalize(raw)
            # xanh = đúng định dạng biển VN, đỏ = đọc được nhưng sai định dạng
            color = (0, 255, 0) if plate else (0, 0, 255)
            cv2.rectangle(frame, (b.x1, b.y1), (b.x2, b.y2), color, 2)
            cv2.putText(frame, plate or raw, (b.x1, max(b.y1 - 8, 24)), cv2.FONT_HERSHEY_SIMPLEX, 1.0, color, 2)
        cv2.putText(frame, f"{(time.time() - t) * 1000:.0f} ms", (8, frame.shape[0] - 10),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 0), 2)
        latest[idx] =cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body = "<body style='background:#111;color:#eee;font-family:sans-serif'>" + "".join(
                f"<h3>cam {i}: {src.split('/')[-1]}</h3><img src='/cam/{i}' style='max-width:100%'>"
                for i, src in enumerate(CAMS)) + "</body>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())
            return
        try:
            idx = int(self.path.removeprefix("/cam/"))
            assert 0 <= idx < len(CAMS)
        except (ValueError, AssertionError):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=alprframeboundary")
        self.end_headers()
        try:
            while True:
                jpg = latest.get(idx)
                if jpg:
                    # boundary dài + Content-Length: boundary ngắn có thể trùng ngẫu nhiên với byte trong JPEG làm trình duyệt ngắt hình
                    self.wfile.write(b"--alprframeboundary\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg) + jpg + b"\r\n")
                time.sleep(0.07)  # ~15 fps là đủ để xem
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass


# mặc định: mọi cam USB theo tên cố định, vì số /dev/videoN đổi khi cam bị cắm lại
CAMS = sys.argv[1:] or sorted(glob.glob("/dev/v4l/by-id/*-video-index0"))
for i, src in enumerate(CAMS):
    threading.Thread(target=capture, args=(i, src), daemon=True).start()
print("Mở http://<ip-pi>:8000")
ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
