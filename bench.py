"""Đo tốc độ các cặp model trên máy đang chạy: python bench.py anh.jpg"""
import sys
import time

import cv2
from fast_alpr import ALPR

im = cv2.imread(sys.argv[1])
for det in ("yolo-v9-t-384-license-plate-end2end", "yolo-v9-t-640-license-plate-end2end"):
    for ocr in ("cct-xs-v2-global-model", "cct-s-v2-global-model"):
        a = ALPR(detector_model=det, ocr_model=ocr)
        a.predict(im)  # khởi động
        t = time.time()
        for _ in range(30):
            r = a.predict(im)
        dt = (time.time() - t) / 30
        print(f"{det[10:13]} + {ocr[:8]}: {dt * 1000:.0f} ms/frame = {1 / dt:.1f} FPS -> {r[0].ocr.text if r and r[0].ocr else None}")
