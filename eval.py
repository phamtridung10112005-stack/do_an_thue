"""Đo độ chính xác + tốc độ nhận diện, dùng ĐÚNG đường đọc biển của app (alpr.read_plates): python eval.py [--verbose]

So "trước" (chỉ detector 256, không sửa ký tự) với "sau" (thêm detector 384 khi 256 không thấy biển + sửa chữ/số theo vị trí):
- Detect: % biển (nhãn polygon YOLO trong dataset_vn) được tìm thấy.
- Đọc đúng: % biển có nhãn chữ (labels.csv) được đọc đúng toàn bộ ký tự.
- anh_test/: ảnh thật tên dạng <gì đó>_<biển>.jpg (có biển 2 dòng).
- Tốc độ: ms/khung trên ảnh có biển và ảnh không có biển (không biển thì "sau" chạy thêm detector 384).
"""
import argparse
import csv
import re
import time
from pathlib import Path

import cv2
import numpy as np

from alpr import make_alpr, normalize, read_plates

HERE = Path(__file__).parent
D = HERE / "dataset_vn"


def old_normalize(text):
    t = re.sub(r"[^A-Z0-9]", "", text.upper())
    return t if re.match(r"^\d{2}[A-Z][A-Z0-9]?\d{4,5}$", t) else None


def evaluate(name, alpr, norm, verbose):
    truth = {(r["file"], int(r["plate_index"])): r["text"] for r in csv.DictReader(open(D / "labels.csv"))}
    n_gt = n_det = n_lab = n_ok = 0
    t_plate = []
    for f in sorted((D / "images/val").glob("*.png")):
        im = cv2.imread(str(f))
        H, W = im.shape[:2]
        t = time.time()
        res = read_plates(alpr, im)
        t_plate.append(time.time() - t)
        for i, line in enumerate((D / "labels/val" / (f.stem + ".txt")).read_text().strip().splitlines()):
            pts = np.array(line.split()[1:], float).reshape(-1, 2) * [W, H]
            (x1, y1), (x2, y2) = pts.min(0), pts.max(0)
            # dự đoán khớp nếu tâm của nó nằm trong biển thật
            hit = [r for r in res if x1 <= (r[0][0] + r[0][2]) / 2 <= x2 and y1 <= (r[0][1] + r[0][3]) / 2 <= y2]
            n_gt += 1
            n_det += bool(hit)
            want = truth.get((f.name, i))
            if want:
                got = norm(hit[0][1]) if hit and hit[0][1] else None
                n_lab += 1
                n_ok += got == want
                if verbose and got != want:
                    print(f"  SAI {f.name}: đúng={want} đọc={got} (thô {hit[0][1] if hit else '-'}, rộng {x2 - x1:.0f}px)")
    real = []
    for p in sorted((HERE / "anh_test").glob("*.jpg")):
        want = p.stem.split("_")[-1]
        got = [norm(r[1]) for r in read_plates(alpr, cv2.imread(str(p))) if r[1]]
        real.append(f"{want}:{'đúng' if want in got else 'SAI ' + str(got)}")
    empty = cv2.imread(str(HERE / "cam_out.jpg"))  # khung cam không có biển
    read_plates(alpr, empty)
    t = time.time()
    for _ in range(10):
        read_plates(alpr, empty)
    ms_empty = (time.time() - t) / 10 * 1000
    ms_plate = sum(t_plate) / len(t_plate) * 1000
    print(f"{name}: detect {n_det}/{n_gt} = {n_det / n_gt:.1%} | đọc đúng {n_ok}/{n_lab} = {n_ok / n_lab:.1%} | "
          f"ảnh thật: {' '.join(real)} | {ms_plate:.0f} ms/khung có biển, {ms_empty:.0f} ms/khung không biển", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    evaluate("TRƯỚC", make_alpr(threads=a.threads, fallback=None), old_normalize, a.verbose)
    evaluate("SAU  ", make_alpr(threads=a.threads), normalize, a.verbose)


if __name__ == "__main__":
    main()
