"""Test căng trên Pi: xe ra vào dày + mọi chức năng + tải đồng thời + dữ liệu rác + khởi động lại app giữa chừng.

    .venv/bin/python soak_test.py 30      # số phút. app.py phải đang chạy với DB TRỐNG (để lại dữ liệu thử). Servo chạy thật.

Mỗi phút in sức khỏe (RAM, nhiệt, sụt áp, cam, FPS, ESP32, khung hỏng, lỗi Python, độ trễ API) và kiểm tra DB nhất quán.
Cuối cùng: mọi xe đã ra, không vé treo, doanh thu khớp từng lượt, không API nào trả lỗi 500.
"""
import json
import random
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 30
DB = "parking.db"
random.seed(2)
errors = []  # (lúc, mô tả) mọi điều bất thường
stop = threading.Event()


def req(method, path, data=None, timeout=15):
    """Trả về (mã HTTP, json hoặc None). Lỗi mạng = mã 0."""
    body = json.dumps(data).encode() if data is not None else None
    r = urllib.request.Request(BASE + path, body, {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if resp.headers.get_content_type() == "application/json" else None)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


def post(path, data):
    code, j = req("POST", path, data)
    if code >= 500 or code == 0:
        errors.append((time.strftime("%H:%M:%S"), f"POST {path} -> {code}"))
    return code


def state():
    return req("GET", "/api/state")[1]


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout.strip()


def jcount(since, pattern):
    return int(sh(f"journalctl -u parking --since '{since}' --no-pager | grep -cE '{pattern}'") or 0)


def rand_plate():
    return f"{random.randint(11, 99)}{random.choice('ABCDEFGHK')}{random.randint(10000, 99999)}"


def misread(p):
    i = random.randrange(len(p) - 5, len(p))
    return p[:i] + str((int(p[i]) + 1) % 10) + p[i + 1:]


# ---------- tải đồng thời: 4 dashboard hỏi trạng thái/thống kê/tìm xe, 2 người xem cam ----------
lat = []


def dashboard_client(n):
    while not stop.is_set():
        t = time.time()
        code, _ = req("GET", random.choice(["/api/state", "/api/state", "/api/stats?days=7", "/api/search?q=" + str(random.randint(1, 99))]))
        if code == 200:
            lat.append(time.time() - t)
        elif code != 0 or not restarting.is_set():
            errors.append((time.strftime("%H:%M:%S"), f"dashboard {n} -> {code}"))
        time.sleep(0.5)


def cam_viewer(gate):
    while not stop.is_set():
        try:
            with urllib.request.urlopen(f"{BASE}/cam/{gate}", timeout=10) as r:
                end = time.time() + 20
                while time.time() < end and not stop.is_set():
                    if not r.read(65536):
                        break
        except Exception:
            time.sleep(1)


# ---------- dữ liệu rác: mọi API phải trả 4xx, không 500, không treo ----------
JUNK = [None, "", "x" * 5000, -1, 10 ** 30, 1.5, True, [], {}, "' OR 1=1 --", "<script>alert(1)</script>", "%%%", "BX999999"]
JUNK_PATHS = ["/api/plate", "/api/card", "/api/paid", "/api/lost", "/api/checkout", "/api/assign", "/api/settings",
              "/api/residents", "/api/blacklist", "/api/session/update", "/api/session/void", "/api/open", "/api/nope"]


def fuzz_once():
    path = random.choice(JUNK_PATHS)
    data = {k: random.choice(JUNK) for k in random.sample(["gate", "plate", "uid", "code", "id", "key", "reason", "owner",
                                                           "apartment", "old_plate", "price_per_hour", "visitor_slots"], 3)}
    if path == "/api/plate":
        data["gate"] = random.choice(["in", "out", "x", None])
    code = post(path, data)
    # rác hợp lệ ngẫu nhiên vẫn có thể 200 (vd quẹt thẻ "BX999999" là mã thẻ hợp lệ) -> chỉ cấm 5xx / treo
    return code


def check_db(where):
    """Bất biến của DB: vé chờ thuộc lượt còn trong bãi, lượt đã trả có tiền, lượt hủy không thu tiền."""
    try:
        d = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
        bad = []
        for code, data in d.execute("SELECT code, data FROM pending_pay"):
            sid = json.loads(data)["session"]
            if not d.execute("SELECT 1 FROM sessions WHERE id=? AND time_out IS NULL", (sid,)).fetchone():
                bad.append(f"vé {code} treo: lượt {sid} không còn trong bãi")
        n = d.execute("SELECT COUNT(*) FROM sessions WHERE kind='visitor' AND paid=1 AND fee<=0").fetchone()[0]
        if n:
            bad.append(f"{n} lượt khách đã trả mà phí <= 0")
        n = d.execute("SELECT COUNT(*) FROM sessions WHERE note LIKE 'Hủy%' AND (paid=1 OR fee<>0)").fetchone()[0]
        if n:
            bad.append(f"{n} lượt hủy mà vẫn thu tiền")
        n = d.execute("SELECT COUNT(*) FROM sessions WHERE time_out IS NOT NULL AND time_out < time_in").fetchone()[0]
        if n:
            bad.append(f"{n} lượt ra trước khi vào")
        d.close()
        for b in bad:
            errors.append((time.strftime("%H:%M:%S"), f"DB ({where}): {b}"))
        return not bad
    except sqlite3.Error as e:
        errors.append((time.strftime("%H:%M:%S"), f"DB không đọc được: {e}"))
        return False


restarting = threading.Event()
start = time.strftime("%Y-%m-%d %H:%M:%S")
for i in range(4):
    threading.Thread(target=dashboard_client, args=(i,), daemon=True).start()
for g in ("in", "out"):
    threading.Thread(target=cam_viewer, args=(g,), daemon=True).start()

post("/api/residents", {"plate": "29A11111", "owner": "Soak", "apartment": "T1"})
plates, cards, done = [], [], {}
t_end, next_report, restart_at, price_checks = time.time() + MINUTES * 60, 0, time.time() + MINUTES * 30, 0
while time.time() < t_end:
    s = state() or {"pending": [], "inside": [], "price": 5000, "unmatched": []}
    r = random.random()
    act = None
    try:
        if r < 0.22 or not (plates or cards):
            act = "vào bằng biển"
            p = rand_plate()
            post("/api/plate", {"gate": "in", "plate": p})
            plates.append(p)
        elif r < 0.40 and plates:
            bad = random.random() < 0.1
            act = "ra bằng biển (đọc lệch)" if bad else "ra bằng biển"
            p = plates.pop(0)
            post("/api/plate", {"gate": "out", "plate": misread(p) if bad else p})
        elif r < 0.52:
            act = "thẻ"
            if cards and random.random() < 0.6:
                post("/api/card", {"uid": cards.pop(0)})
            else:
                uid = f"{random.getrandbits(32):08X}"
                post("/api/card", {"uid": uid})
                cards.append(uid)
        elif r < 0.58:
            act = "cư dân"
            post("/api/plate", {"gate": random.choice(["in", "out"]), "plate": "29A11111"})
        elif r < 0.63 and s["inside"]:
            act = "sửa biển"
            x = random.choice(s["inside"])
            np = rand_plate()
            if post("/api/session/update", {"id": x["id"], "plate": np}) == 200 and x["plate"] in plates:
                plates[plates.index(x["plate"])] = np
        elif r < 0.67 and s["inside"]:
            act = "hủy lượt"
            x = random.choice(s["inside"])
            if post("/api/session/void", {"id": x["id"], "reason": "test căng: xe quay đầu"}) == 200:
                plates = [p for p in plates if p != x["plate"]]
                cards = [c for c in cards if c != x["card"]]
        elif r < 0.70:
            act = "đổi giá"
            price = random.choice([4000, 5000, 6000, 8000])
            post("/api/settings", {"price_per_hour": price})
            p = rand_plate()  # vé ngay sau khi đổi giá phải tính đúng giá mới
            post("/api/plate", {"gate": "in", "plate": p})
            post("/api/plate", {"gate": "out", "plate": p})
            t = [v for v in (state() or {"pending": []})["pending"] if v["plate"] == p]
            price_checks += 1
            if not t or t[0]["amount"] != price:
                errors.append((time.strftime("%H:%M:%S"), f"đổi giá {price}: vé {p} tính {t and t[0]['amount']}"))
        elif r < 0.74:
            act = "sửa cư dân"
            post("/api/residents", {"plate": "29A11111", "owner": f"Soak {random.randint(1, 9)}", "apartment": "T1",
                                    "old_plate": "29A11111"})
        elif r < 0.78 and s["inside"]:
            act = "mất thẻ / tính tiền tay"
            x = random.choice([v for v in s["inside"] if v["kind"] == "visitor"] or [None])
            if x:
                post("/api/lost" if x["card"] and random.random() < 0.5 else "/api/checkout", {"id": x["id"]})
        elif r < 0.85:
            act = "dữ liệu rác"
            for _ in range(5):
                fuzz_once()
        else:
            act = "mở tay"
            post("/api/open", {"gate": random.choice(["in", "out"])})
        done[act] = done.get(act, 0) + 1
        time.sleep(1)
        for v in (state() or {"pending": []})["pending"]:  # bảo vệ thu tiền (cả vé không khớp: đã kiểm tra xe)
            post("/api/paid", {"code": v["code"]})
    except Exception as e:
        errors.append((time.strftime("%H:%M:%S"), f"{act}: {e!r}"))

    if time.time() > restart_at and not restarting.is_set():  # khởi động lại app giữa chừng: vé chờ phải còn
        restarting.set()
        p = rand_plate()
        post("/api/plate", {"gate": "in", "plate": p})
        post("/api/plate", {"gate": "out", "plate": p})
        before = [v["code"] for v in (state() or {"pending": []})["pending"]]
        sh("pkill -f '^/home/admin/alpr_bienso/.venv/bin/python app.py'")
        for _ in range(60):
            time.sleep(1)
            if state():
                break
        after = [v["code"] for v in (state() or {"pending": []})["pending"]]
        print(time.strftime("%H:%M:%S"), f"KHỞI ĐỘNG LẠI APP: vé chờ trước {before}, sau {after}", flush=True)
        if not set(before) <= set(after):
            errors.append((time.strftime("%H:%M:%S"), f"mất vé chờ sau khởi động lại: {set(before) - set(after)}"))
        plates.append(p)

    if time.time() >= next_report:
        next_report = time.time() + 60
        st = state()
        pid = sh("systemctl show -p MainPID --value parking")
        rss = sh(f"ps -o rss= -p {pid}")
        ok_db = check_db("định kỳ")
        l50 = sorted(lat[-200:])[len(lat[-200:]) // 2] * 1000 if lat else 0
        l95 = sorted(lat[-200:])[int(len(lat[-200:]) * 0.95)] * 1000 if lat else 0
        print(time.strftime("%H:%M:%S"),
              f"RAM={int(rss) // 1024 if rss.isdigit() else rss}MB {sh('vcgencmd measure_temp')} {sh('vcgencmd get_throttled')}",
              "cam=" + ("".join("T" if g["online"] else "F" for g in st["gates"].values()) if st else "?"),
              f"esp={'ok' if st and st['esp'] else 'MẤT'} api_giữa={l50:.0f}ms api_95%={l95:.0f}ms trong_bãi={len(st['inside']) if st else '?'}",
              f"BOOT={jcount(start, 'BOOT ')} esp_mất={jcount(start, 'ESP32 mất')} khung_hỏng={jcount(start, 'Corrupt JPEG|Invalid SOS')}",
              f"traceback={jcount(start, 'Traceback')} db={'ok' if ok_db else 'LỖI'} lỗi={len(errors)}", flush=True)
    time.sleep(random.uniform(1, 3))

# dọn: cho mọi xe ra, tính tiền tay xe cam đọc sai, thu hết vé
stop.set()
for p in plates:
    post("/api/plate", {"gate": "out", "plate": p})
for uid in cards:
    post("/api/card", {"uid": uid})
time.sleep(2)
for x in (state() or {"inside": []})["inside"]:
    if x["kind"] == "visitor" and not any(v["session"] == x["id"] for v in state()["pending"]):
        post("/api/checkout", {"id": x["id"]})
for v in state()["pending"]:
    post("/api/paid", {"code": v["code"]})
post("/api/settings", {"price_per_hour": 5000})
s = state()
left = [x for x in s["inside"] if x["kind"] == "visitor"]
d = sqlite3.connect(DB)
total = d.execute("SELECT COALESCE(SUM(fee), 0) FROM sessions WHERE paid=1").fetchone()[0]
stats = req("GET", "/api/stats?days=366")[1]  # cả kỳ: test chạy qua nửa đêm thì "hôm nay" chỉ tính từ 0h
check_db("cuối")
if stats and stats["revenue"] != total:
    errors.append(("cuối", f"thống kê doanh thu {stats['revenue']} khác tổng từng lượt {total}"))
print("Thao tác:", done)
print(f"Kiểm tra giá sau khi đổi: {price_checks} lần | API dashboard: {len(lat)} lần gọi thành công")
print("Còn trong bãi (khách):", len(left), "| vé chờ treo:", len(s["pending"]), "| doanh thu:", total, "| thống kê:", stats and stats["revenue"])
print("Lỗi Python trong log app:", jcount(start, "Traceback"))
for e in errors[:15]:
    print("  LỖI", *e)
print("KẾT QUẢ:", "ĐẠT" if not left and not s["pending"] and not errors and not jcount(start, "Traceback") else "CÓ VẤN ĐỀ",
      f"({len(errors)} lỗi)")
