"""Tách thời gian detector / OCR và thử số luồng ONNX Runtime: python profile_pi.py"""
import time
from pathlib import Path

import cv2
import onnxruntime as ort
from fast_alpr import ALPR

ims = [cv2.imread(str(f)) for f in sorted((Path(__file__).parent / "dataset_vn/images/val").glob("*.png"))[:40]]
print("kích thước ảnh:", ims[0].shape)
for threads in (2, 3, 2, 3, 4, 0):  # 0 = mặc định của ORT; lặp lại để thấy độ nhiễu
    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    a = ALPR(detector_model="yolo-v9-t-256-license-plate-end2end", ocr_model="cct-xs-v2-global-model",
             detector_sess_options=so, ocr_sess_options=so)
    a.predict(ims[0])
    td = to = 0.0
    for im in ims:
        t = time.time()
        dets = a.detector.predict(im)
        td += time.time() - t
        t = time.time()
        for d in dets:
            b = d.bounding_box
            a.ocr.predict(im[max(b.y1, 0):b.y2, max(b.x1, 0):b.x2])
        to += time.time() - t
    n = len(ims)
    print(f"threads={threads}: detect {td / n * 1000:.0f} ms + ocr {to / n * 1000:.0f} ms = {(td + to) / n * 1000:.0f} ms/ảnh")
