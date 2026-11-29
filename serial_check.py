"""Reset ESP32 rồi in mọi dòng nó gửi trong N giây: python serial_check.py COM5 [giây]"""
import sys
import time

import serial

port, secs = sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 5
with serial.Serial(port, 115200, timeout=0.5) as s:
    s.dtr, s.rts = False, True  # giữ EN thấp = reset
    time.sleep(0.1)
    s.rts = False
    end = time.time() + secs
    while time.time() < end:
        line = s.readline().decode("ascii", "ignore").strip()
        if line:
            print(line, flush=True)
