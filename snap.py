"""Chụp 1 ảnh từ mỗi cam để kiểm tra: python snap.py 0 2  -> cam0.jpg, cam2.jpg"""
import sys

import cv2

for idx in sys.argv[1:]:
    cap = cv2.VideoCapture(int(idx), cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    ok = frame = None
    for _ in range(20):  # bỏ các frame đầu để cam tự chỉnh sáng
        ok, frame = cap.read()
    fps = cap.get(cv2.CAP_PROP_FPS)
    cap.release()
    if ok:
        cv2.imwrite(f"cam{idx}.jpg", frame)
        print(f"cam {idx}: OK {frame.shape[1]}x{frame.shape[0]} @ {fps:.0f}fps, sáng TB {frame.mean():.0f}/255")
    else:
        print(f"cam {idx}: KHÔNG đọc được frame")
