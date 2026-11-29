"""Cầu nối khi ESP32 cắm ở laptop thay vì cắm vào Pi: python serial_bridge.py COM5 admin@192.168.0.106

Mở SSH tunnel ngược (Pi:7000 -> laptop:7000) rồi chuyển byte qua lại giữa cổng COM và tunnel.
Trên Pi đặt SERIAL_PORT = "socket://localhost:7000" trong config.py. Cắm ESP32 thẳng vào Pi thì đổi lại "auto".
Không cần mở firewall: chỉ nghe ở 127.0.0.1, laptop là bên gọi SSH sang Pi.
"""
import socket
import subprocess
import sys
import threading
import time

import serial

COM, PI = sys.argv[1], sys.argv[2]
PORT = 7000

# shortcut: tunnel rớt thì phải chạy lại script, chưa tự nối lại
subprocess.Popen(["ssh", "-N", "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
                  "-R", f"{PORT}:127.0.0.1:{PORT}", PI])

srv = socket.create_server(("127.0.0.1", PORT))
print(f"Cầu nối {COM} <-> {PI}:{PORT}, Ctrl+C để dừng", flush=True)
while True:
    conn, _ = srv.accept()
    print("Pi đã nối", flush=True)
    try:
        with serial.Serial(COM, 115200, timeout=0.1) as ser:
            def com_to_net():
                try:
                    while True:
                        data = ser.read(256)
                        if data:
                            conn.sendall(data)
                except (OSError, serial.SerialException):
                    pass  # vòng chính đóng cổng/kết nối: thread này tự dừng
            threading.Thread(target=com_to_net, daemon=True).start()
            while True:
                data = conn.recv(256)
                if not data:
                    break
                ser.write(data)
    except (OSError, serial.SerialException) as e:
        print("Ngắt:", e, flush=True)
        time.sleep(1)  # cổng COM đang bận/rút ra: chờ rồi nhận kết nối mới
    finally:
        conn.close()
    print("Pi ngắt kết nối, chờ nối lại", flush=True)
