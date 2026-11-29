"""Nhận diện biển số cho bãi xe. Nguồn: cam USB (số), file video, file ảnh, hoặc thư mục ảnh.

    python alpr.py                # cam USB số 0
    python alpr.py video.mp4
    python alpr.py anh_test/      # thư mục ảnh, mỗi ảnh đọc độc lập
"""
import argparse
import csv
import re
import time
from collections import Counter, deque
from datetime import datetime
from pathlib import Path

import cv2
from fast_alpr import ALPR
from fast_alpr.default_detector import DefaultDetector

IMG_EXT = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
# shortcut: chỉ khớp biển dân sự (59A12345, 59X112345, 29LD12345), chưa có biển quân đội/ngoại giao
PLATE_RE = re.compile(r"^\d{2}[A-Z][A-Z0-9]?\d{4,5}$")
# OCR hay nhầm chữ/số giống hình. Biển VN: 2 số tỉnh, 1 chữ seri, (1 chữ hoặc số), 4-5 số -> sửa theo vị trí.
TO_DIGIT = str.maketrans("ODQILTZBSGA", "00011125864")
TO_LETTER = str.maketrans("085264", "DBSZGA")  # seri không có chữ O/I/Q nên 0 -> D


def normalize(text):
    """Bỏ dấu '-', '.', khoảng trắng, sửa chữ/số nhầm theo vị trí; None nếu không đúng định dạng biển VN."""
    t = re.sub(r"[^A-Z0-9]", "", text.upper())
    if 7 <= len(t) <= 10:
        # ký tự thứ 4 để nguyên: có thể là số (59X1) hoặc chữ (29LD, 60FL); đoán theo danh sách seri làm sai biển thật
        t = t[:2].translate(TO_DIGIT) + t[2].translate(TO_LETTER) + t[3] + t[4:].translate(TO_DIGIT)
    # mã tỉnh từ 11 trở lên: "08A..." là OCR đọc nhầm số đầu, bỏ để các khung khác bỏ phiếu
    return t if PLATE_RE.match(t) and int(t[:2]) >= 11 else None


def make_alpr(det="yolo-v9-t-256-license-plate-end2end", ocr="cct-xs-v2-global-model", conf=0.4, threads=4,
              fallback="yolo-v9-t-384-license-plate-end2end"):
    """Detector 256 (nhanh) + OCR cct-xs; khi 256 không thấy biển nào thì thử detector 384 (xem read_plates).

    Đo trên dataset_vn: 256 không hề thấy biển vuông 2 dòng (đuôi nhiều ô tô VN), 384 thì thấy;
    nhưng chỉ dùng 384 thì biển 1 dòng kém hơn (94% so với 96%) và chậm gấp ~2 lần, nên chỉ dùng làm phương án phụ.
    Tắt spin-wait: mặc định luồng ORT quay vòng chờ việc, tranh CPU với luồng đọc cam (đo trên Pi 4: nhanh hơn ~26%).
    """
    import onnxruntime as ort

    so = ort.SessionOptions()
    so.intra_op_num_threads = threads
    so.add_session_config_entry("session.intra_op.allow_spinning", "0")
    alpr = ALPR(detector_model=det, ocr_model=ocr, detector_conf_thresh=conf,
                detector_sess_options=so, ocr_sess_options=so)
    alpr.fallback = DefaultDetector(fallback, conf, sess_options=so) if fallback else None
    return alpr


def read_plates(alpr, frame, fallback=True):
    """Tìm và đọc mọi biển trong khung. Trả về [((x1, y1, x2, y2), chữ OCR thô, biển chuẩn hóa hoặc None)].

    fallback=False: bỏ qua detector 384 ở khung này (chậm gấp ~3 lần khung không biển trên Pi 4).
    Sau mỗi lần gọi, alpr.used_fallback cho biết biển tìm được có phải nhờ detector 384 không.
    """
    dets = alpr.detector.predict(frame)
    alpr.used_fallback = False
    if not dets and fallback and alpr.fallback:
        dets = alpr.fallback.predict(frame)
        alpr.used_fallback = bool(dets)
    H, W = frame.shape[:2]
    out = []
    for d in dets:
        b = d.bounding_box
        x1, y1, x2, y2 = max(b.x1, 0), max(b.y1, 0), min(b.x2, W), min(b.y2, H)
        if x2 <= x1 or y2 <= y1:
            continue
        r = alpr.ocr.predict(frame[y1:y2, x1:x2])
        text = r.text if r and r.text else ""
        out.append(((x1, y1, x2, y2), text, normalize(text) if text else None))
    return out


class Voter:
    """Chốt một biển từ nhiều khung liên tiếp, chống đọc nhầm lẻ tẻ.

    Chốt khi trong `window` khung gần nhất có >= `need` lần đọc giống hệt; nếu chưa có thì gộp theo từng ký tự
    các lần đọc cùng độ dài (mỗi vị trí cần >= `need` phiếu): xe chạy qua, mỗi khung sai một chỗ khác nhau vẫn chốt được.
    """

    def __init__(self, window=8, need=3):
        self.recent, self.need = deque(maxlen=window), need

    def add(self, plate):
        """plate: biển đọc được ở khung này (None nếu không). Trả về biển đã chốt hoặc None."""
        self.recent.append(plate)
        reads = [p for p in self.recent if p]
        best = Counter(reads).most_common(1)
        if best and best[0][1] >= self.need:
            self.recent.clear()
            return best[0][0]
        same = Counter(len(p) for p in reads).most_common(1)
        if not same or same[0][1] < self.need + 1:  # gộp ký tự cần nhiều phiếu hơn 1 chút cho chắc
            return None
        group = [p for p in reads if len(p) == same[0][0]]
        cols = [Counter(c).most_common(1)[0] for c in zip(*group)]
        fused = "".join(ch for ch, _ in cols)
        if all(n >= self.need for _, n in cols) and normalize(fused) == fused:
            self.recent.clear()
            return fused
        return None


def open_cam(src):
    """Mở cam USB theo số (0) hoặc đường dẫn (/dev/v4l/by-id/...), MJPG 640x480, buffer 1 để không đọc frame cũ.

    640x480 chứ không 720p: đo trên Pi 4, cam TOSHIBA ở 720p@30 cho ~85-250 khung MJPG hỏng/phút (hình sọc, rè),
    hạ xuống 15 fps thì cam treo (select timeout); 640x480@30 thì 0 khung hỏng. Cam Generic cũng chỉ có 640x480.
    """
    cap = cv2.VideoCapture(int(src) if str(src).isdigit() else src, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap


def frames(source):
    """Sinh (tên file, frame); tên rỗng nếu là cam/video."""
    p = Path(source)
    if p.is_dir() or p.suffix.lower() in IMG_EXT:
        files = sorted(f for f in p.iterdir() if f.suffix.lower() in IMG_EXT) if p.is_dir() else [p]
        for f in files:
            img = cv2.imread(str(f))
            if img is not None:
                yield f.name, img
        return
    cap = cv2.VideoCapture(int(source) if source.isdigit() else source)
    if source.isdigit():
        # chưa thử với cam thật: MJPG để cam USB đạt 30fps ở 720p, buffer 1 để không đọc frame cũ
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    if not cap.isOpened():
        raise SystemExit(f"Không mở được nguồn: {source}")
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            yield "", frame
    finally:
        cap.release()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", nargs="?", default="0")
    ap.add_argument("--log", default="plates.csv")
    ap.add_argument("--votes", type=int, default=3, help="số lần đọc trùng trong 10 frame gần nhất để chấp nhận")
    ap.add_argument("--cooldown", type=float, default=10, help="giây trước khi ghi lại cùng một biển")
    ap.add_argument("--show", action="store_true", help="hiện cửa sổ xem trực tiếp")
    args = ap.parse_args()

    p = Path(args.source)
    single = p.is_dir() or p.suffix.lower() in IMG_EXT
    votes = 1 if single else args.votes
    alpr = make_alpr()  # lần đầu chạy sẽ tự tải ONNX
    voter = Voter(need=votes)
    last_logged = {}  # biển -> thời điểm ghi

    with open(args.log, "a", newline="", encoding="utf-8") as fh:
        log = csv.writer(fh)
        for name, frame in frames(args.source):
            results = [x for x in read_plates(alpr, frame) if x[1]]
            plate = None
            if results:
                # nhiều biển trong khung -> lấy biển to nhất (xe gần cam nhất)
                (x1, y1, x2, y2), raw, plate = max(results, key=lambda x: x[0][2] - x[0][0])
                if args.show:
                    cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
                    cv2.putText(frame, raw, (x1, y1 - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
            if single:
                print(f"{name}: {plate or 'không đọc được'}" + (f" (raw: {results[0][1]})" if results and not plate else ""))
            best = voter.add(plate)
            now = time.time()
            if best and (single or now - last_logged.get(best, 0) > args.cooldown):
                last_logged[best] = now
                log.writerow([datetime.now().isoformat(timespec="seconds"), best, name])
                fh.flush()
                if not single:
                    print(datetime.now().strftime("%H:%M:%S"), best)
            if args.show:
                cv2.imshow("alpr", frame)
                if cv2.waitKey(500 if single else 1) & 0xFF == ord("q"):
                    break


assert normalize("59A-123.45") == "59A12345"
assert normalize("59-X1 123.45") == "59X112345"
assert normalize("29LD-123.45") == "29LD12345"
assert normalize("ABC123") is None
assert normalize("5IG-1Z3.45") == "51G12345"  # I nhầm với 1, Z nhầm với 2 ở vị trí chữ số
assert normalize("60FL-742.0") == "60FL7420"  # seri 2 chữ giữ nguyên
assert normalize("518-12345") == "51B12345"  # 8 nhầm với B ở vị trí seri
assert normalize("08A29814") is None  # không có mã tỉnh 08
_v = Voter(need=3)
assert [_v.add(p) for p in ("59X112345", "59X112346", "59X172345", "59X112345")] == [None, None, None, "59X112345"]
_v = Voter(need=3)  # 4 lần đọc, không lần nào trùng hẳn, nhưng mỗi ký tự đúng ở >= 3 lần
assert [_v.add(p) for p in ("51G12340", "51G12385", "51G92345", "51G12345")][-1] == "51G12345"

if __name__ == "__main__":
    main()
