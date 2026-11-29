"""Bãi đỗ xe chung cư, chạy trên Pi: python app.py  -> dashboard http://<ip-pi>:8000

Pi là đầu não: 2 cam đọc biển số; ESP32 (USB serial) điều khiển 2 servo, đọc RFID. QR thanh toán hiện trên dashboard.
- Cư dân (biển có trong danh sách): cam đọc được biển là tự mở cổng, miễn phí.
- Khách vãng lai: quẹt thẻ RFID. Thẻ chưa có phiên mở = vào (mở cổng vào);
  thẻ đang có phiên = ra (hiện VietQR đúng số tiền, trả xong mới mở cổng ra).
Chưa có ESP32 / cam thì app vẫn chạy; dùng các nút giả lập trên dashboard.

Đặt DASHBOARD_PASSWORD trong config.py để bắt đăng nhập trước khi xem cam / mở cổng.
"""
import csv
import glob
import hashlib
import hmac
import io
import json
import math
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import cv2
import numpy as np

import config
from alpr import Voter, make_alpr, normalize, open_cam, read_plates

HERE = Path(__file__).parent
PHOTOS = HERE / "photos"
PHOTOS.mkdir(exist_ok=True)
lock = threading.RLock()
db = sqlite3.connect(HERE / "parking.db", check_same_thread=False, isolation_level=None)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS residents(plate TEXT PRIMARY KEY, owner TEXT, apartment TEXT);
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY, kind TEXT, plate TEXT, card TEXT,
    time_in REAL, time_out REAL, fee INTEGER DEFAULT 0, paid INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(t REAL, msg TEXT);
CREATE TABLE IF NOT EXISTS blacklist(plate TEXT PRIMARY KEY, reason TEXT, t REAL);
-- vé chờ trả tiền (khởi động lại app không mất), mọi khoản tiền vào đã thấy (key = mã tham chiếu ngân hàng,
-- code = vé đã gán, NULL = chưa khớp vé nào), và mốc đọc giao dịch SePay
CREATE TABLE IF NOT EXISTS pending_pay(code TEXT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS transfers(key TEXT PRIMARY KEY, t REAL, amount INTEGER, content TEXT, code TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
CREATE INDEX IF NOT EXISTS sessions_open ON sessions(time_out, kind, card);
CREATE INDEX IF NOT EXISTS sessions_in ON sessions(time_in);
CREATE INDEX IF NOT EXISTS sessions_plate ON sessions(plate);
""")
# cột thêm sau (DB cũ chưa có thì thêm vào): plate_out = biển cam cổng ra đọc lúc khách ra (so với biển lúc vào),
# note = "Hủy: <lý do>" khi bảo vệ hủy lượt, pay_how = cách xác nhận tiền (SePay / xác nhận tay / bảo vệ gán tay)
_cols = [r[1] for r in db.execute("PRAGMA table_info(sessions)")]
for _c in ("plate_out", "note", "pay_how"):
    if _c not in _cols:
        db.execute(f"ALTER TABLE sessions ADD COLUMN {_c} TEXT")
# cookie đăng nhập = HMAC của mật khẩu: không lưu phiên, đổi mật khẩu là mọi cookie cũ hết hiệu lực
AUTH_TOKEN = hmac.new(config.DASHBOARD_PASSWORD.encode(), b"parking-dashboard", hashlib.sha256).hexdigest() \
    if config.DASHBOARD_PASSWORD else None

# frame/seq: khung mới nhất (luồng đọc cam ghi); boxes: kết quả nhận diện gần nhất để vẽ lên hình xem trực tiếp
gates = {g: {"online": False, "plate": None, "plate_t": 0.0, "used_t": 0.0, "jpg": None, "last_open": {},
             "frame": None, "seq": 0, "boxes": [], "boxes_t": 0.0, "viewers": 0, "fps": 0.0, "active": False, "bad": False}
         for g in ("in", "out")}
detect_wake = threading.Event()  # luồng đọc cam báo có khung mới cho luồng nhận diện
# mã thanh toán (BX12) -> {"session", "amount", "paid", "payload", "card", "plate", "t", ...}; bản sao trong bảng pending_pay
pending = {r[0]: json.loads(r[1]) for r in db.execute("SELECT code, data FROM pending_pay")}
esp = None  # Esp(), tạo trong main


# ---------- VietQR & tiền ----------

def tlv(tag, val):
    return f"{tag}{len(val):02d}{val}"


def crc16(s):
    """CRC-16/CCITT-FALSE theo chuẩn EMVCo."""
    crc = 0xFFFF
    for b in s.encode():
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return f"{crc:04X}"


def vietqr(amount, note):
    """Chuỗi VietQR động (có sẵn số tiền + nội dung), mọi app ngân hàng VN quét được."""
    bank = tlv("00", "A000000727") + tlv("01", tlv("00", config.BANK_BIN) + tlv("01", config.ACCOUNT_NO)) + tlv("02", "QRIBFTTA")
    p = (tlv("00", "01") + tlv("01", "12") + tlv("38", bank) + tlv("53", "704") + tlv("54", str(amount))
         + tlv("58", "VN") + tlv("62", tlv("08", note)) + "6304")
    return p + crc16(p)


# chỉnh trên dashboard (tab Cài đặt), lưu bảng kv; chưa chỉnh thì lấy từ config.py. tên -> (biến config, nhỏ nhất, lớn nhất)
SETTINGS = {"price_per_hour": ("PRICE_PER_HOUR", 1000, 1_000_000), "lost_card_fee": ("LOST_CARD_FEE", 0, 5_000_000),
            "visitor_slots": ("VISITOR_SLOTS", 0, 5000)}


def setting(name):
    r = db.execute("SELECT v FROM kv WHERE k=?", ("set:" + name,)).fetchone()
    return int(r[0]) if r else getattr(config, SETTINGS[name][0])


def calc_fee(t_in, t_out):
    return max(1, math.ceil((t_out - t_in) / 3600)) * setting("price_per_hour")


# ---------- ESP32 ----------

class Esp:
    """USB serial 115200, mỗi lệnh một dòng (xem firmware/esp32_gate/esp32_gate.ino)."""

    def __init__(self):
        self.ser = None
        self.port = None
        self.wlock = threading.Lock()  # nhiều luồng cùng gửi lệnh: không để 2 dòng lẫn vào nhau
        threading.Thread(target=self._loop, daemon=True).start()

    def _find_port(self):
        if config.SERIAL_PORT != "auto":
            # socket://host:port = ESP32 cắm ở máy khác (cầu nối mạng), dùng khi thử nghiệm
            return config.SERIAL_PORT if "://" in config.SERIAL_PORT or Path(config.SERIAL_PORT).exists() else None
        for p in sorted(glob.glob("/dev/serial/by-id/*")):
            if re.search(r"CP210|CH340|CH910|CH9102|1a86|Silicon_Labs|Espressif|USB_Serial", p, re.I):
                return p
        return None

    def _loop(self):
        import serial
        while True:
            port = self._find_port()
            if not port:
                time.sleep(2)
                continue
            try:
                # DTR/RTS nối vào chân EN/IO0 của ESP32 qua mạch tự nạp code: chỉ RTS bật (DTR tắt) là ESP32 reset,
                # barie sập về đóng ngay. Kernel bật cả hai khi mở cổng; giữ nguyên cả hai bật thì không có lúc nào
                # chỉ RTS bật. (Tắt cả hai thì pyserial tắt DTR trước RTS -> reset, đo được trên Pi.)
                s = serial.serial_for_url(port, 115200, timeout=1, do_not_open=True)
                s.dtr = s.rts = True
                s.open()
                with s:
                    self.ser, self.port = s, port
                    log(f"ESP32 kết nối: {port}")
                    while True:
                        line = s.readline().decode("ascii", "ignore").strip()
                        if line.startswith("CARD "):
                            on_card(line[5:])
                        elif line == "RFID LOI":
                            log("CẢNH BÁO: đầu đọc thẻ RFID không trả lời (lỏng dây/thiếu nguồn). Khách dùng biển số")
                        elif line:
                            print("ESP32:", line, flush=True)
            except (serial.SerialException, OSError) as e:
                if self.ser:
                    log(f"ESP32 mất kết nối: {e}")
                self.ser = None
                time.sleep(2)

    def send(self, cmd):
        print("-> ESP32:", cmd, flush=True)
        s = self.ser
        if not s:
            return False
        try:
            with self.wlock:
                s.write((cmd + "\n").encode("ascii", "ignore"))
            return True
        except Exception:
            return False  # vòng đọc sẽ tự phát hiện mất kết nối


# ---------- Logic bãi xe ----------

def log(msg):
    print(datetime.now().strftime("%H:%M:%S"), msg, flush=True)
    with lock:
        db.execute("INSERT INTO events VALUES (?, ?)", (time.time(), msg))


def tft(cmd):
    # một màn hình chung: đang chờ thanh toán thì giữ nguyên QR, không ghi đè lời chào
    if not pending:
        esp.send(cmd)


def open_gate(gate, why):
    name = "vào" if gate == "in" else "ra"
    if esp.send("OPEN IN" if gate == "in" else "OPEN OUT"):
        log(f"Mở cổng {name}: {why}")
    else:  # không bắt đầu bằng "Mở cổng" để dashboard không vẽ barie nhấc lên
        log(f"CẢNH BÁO: ESP32 chưa kết nối, KHÔNG mở được cổng {name} ({why}). Mở tay barie.")


def is_resident(plate):
    return db.execute("SELECT 1 FROM residents WHERE plate=?", (plate,)).fetchone() is not None


def blacklisted(plate):
    r = plate and db.execute("SELECT reason FROM blacklist WHERE plate=?", (plate,)).fetchone()
    return r and (r[0] or "không ghi lý do")


def near(a, b):
    """Hai biển cùng độ dài, khác nhau đúng 1 ký tự (cam đọc nhầm 1 ký tự)."""
    return bool(a and b) and len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1


def open_visitor(plate):
    return db.execute("SELECT * FROM sessions WHERE kind='visitor' AND plate=? AND time_out IS NULL", (plate,)).fetchone()


OUT_MATCH_S = 10  # giây: biển cam cổng ra đọc được coi là của xe đang quẹt thẻ ra (đối chiếu biển)


def recent_plate(gate, now):
    """Biển cam cổng này vừa đọc (chưa dùng cho phiên nào, không phải cư dân), hoặc None."""
    g = gates[gate]
    age = config.VISITOR_PLATE_MAX_AGE if gate == "in" else OUT_MATCH_S
    ok = g["plate"] and now - g["plate_t"] < age and g["used_t"] != g["plate_t"]
    return g["plate"] if ok and not is_resident(g["plate"]) else None


def plate_in(plate, now):
    """Biển là vé: khách lạ vào không cần thẻ, phiên ghi theo biển."""
    if open_visitor(plate):
        return  # đã có phiên: xe đứng lâu ở cổng bị đọc lại
    if visitors_inside() >= setting("visitor_slots"):
        log(f"Từ chối biển {plate}: hết chỗ cho khách ({setting('visitor_slots')} chỗ)")
        return
    sid = db.execute("INSERT INTO sessions(kind, plate, time_in) VALUES ('visitor', ?, ?)", (plate, now)).lastrowid
    gates["in"]["used_t"] = gates["in"]["plate_t"]
    snapshot("in", sid, now, "in")
    open_gate("in", f"khách biển {plate} (biển là vé)")


def plate_out(plate, now):
    """Biển là vé: cổng ra đọc biển thì tự tính tiền. Đọc lệch 1 ký tự thì vẫn tìm phiên nhưng bắt bảo vệ xác nhận."""
    s = open_visitor(plate)
    if s is None:
        cands = [r for r in db.execute("SELECT * FROM sessions WHERE kind='visitor' AND time_out IS NULL AND plate IS NOT NULL")
                 if near(r["plate"], plate)]
        if len(cands) != 1:
            # không có phiên theo biển này: có thể là thẻ VỪA quẹt ra mà xe mang biển khác. Chỉ gắn cho đúng 1 vé thẻ
            # mới nhất, trong OUT_MATCH_S giây (xe đứng ở cổng: cam đọc biển gần như cùng lúc quẹt thẻ).
            # Gắn cho mọi vé gần đây thì nhiều xe ra liền nhau bị báo nhầm hàng loạt (đo được khi chạy thử 30 phút).
            recent = [(code, p) for code, p in pending.items()
                      if p["card"] and p["plate"] and not p["mismatch"] and now - p["t"] < OUT_MATCH_S]
            if recent:
                code, p = max(recent, key=lambda cp: cp[1]["t"])
                if p["plate"] != plate:
                    p["mismatch"] = plate
                    save_pending(code)
                    gates["out"]["used_t"] = gates["out"]["plate_t"]
                    log(f"CẢNH BÁO: biển không khớp {code}: vào {p['plate']}, ra {plate}. Kiểm tra xe trước khi mở cổng")
            return
        s = cands[0]
    if any(p["session"] == s["id"] for p in pending.values()):
        return  # đang chờ trả tiền rồi
    checkout(s, now, out_plate=plate)


def on_plate(gate, plate):
    """Cam đã đọc chắc một biển (đa số phiếu qua nhiều frame)."""
    with lock:
        g = gates[gate]
        now = time.time()
        g["plate"], g["plate_t"] = plate, now
        why = blacklisted(plate)
        if why:
            if now - g["last_open"].get(plate, 0) >= config.PLATE_COOLDOWN:
                g["last_open"][plate] = now
                log(f"CẢNH BÁO: biển bị chặn {plate} ở cổng {'vào' if gate == 'in' else 'ra'} ({why})")
            return
        if now - g["last_open"].get(plate, 0) < config.PLATE_COOLDOWN:
            return
        if not is_resident(plate):
            if config.PLATE_AS_TICKET:
                g["last_open"][plate] = now
                (plate_in if gate == "in" else plate_out)(plate, now)
            return
        g["last_open"][plate] = now
        if gate == "in":
            # xe đứng lâu ở cổng bị đọc lại sau cooldown: không tạo thêm phiên trùng
            if not db.execute("SELECT 1 FROM sessions WHERE kind='resident' AND plate=? AND time_out IS NULL", (plate,)).fetchone():
                sid = db.execute("INSERT INTO sessions(kind, plate, time_in) VALUES ('resident', ?, ?)", (plate, now)).lastrowid
                snapshot("in", sid, now, "in")
            tft(f"MSG Xin chao|{plate}")
        else:
            for r in db.execute("SELECT id, time_in FROM sessions WHERE kind='resident' AND plate=? AND time_out IS NULL",
                                (plate,)).fetchall():
                snapshot("out", r["id"], r["time_in"], "out")
            db.execute("UPDATE sessions SET time_out=?, plate_out=? WHERE kind='resident' AND plate=? AND time_out IS NULL",
                       (now, plate, plate))
            tft(f"MSG Tam biet|{plate}")
        open_gate(gate, f"cư dân {plate}")


def on_card(uid):
    """Một đầu đọc RFID dùng chung: thẻ chưa có phiên mở = vào, đang có phiên = ra."""
    uid = uid.strip().upper()
    if not re.fullmatch(r"[0-9A-F]{4,20}", uid):
        return
    with lock:
        now = time.time()
        s = db.execute("SELECT * FROM sessions WHERE kind='visitor' AND card=? AND time_out IS NULL", (uid,)).fetchone()
        if s is None:
            g = gates["in"]
            # xe vừa vào bằng biển (chưa có thẻ) mà khách vẫn quẹt thẻ: gắn thẻ làm vé dự phòng, không tạo phiên thứ 2
            last = g["plate"] if g["plate"] and now - g["plate_t"] < config.VISITOR_PLATE_MAX_AGE else None
            t = last and open_visitor(last)
            if t and not t["card"]:
                db.execute("UPDATE sessions SET card=? WHERE id=?", (uid, t["id"]))
                log(f"Gắn thẻ {uid} cho khách biển {last} (đã vào bằng biển)")
                return
            # used_t: biển này đã gắn cho một thẻ/phiên rồi thì thẻ quẹt tiếp theo không lấy lại
            plate = recent_plate("in", now)
            if blacklisted(plate):
                tft("MSG Khong duoc vao|Lien he bao ve")
                log(f"Từ chối thẻ {uid}: biển {plate} đang bị chặn")
                return
            if visitors_inside() >= setting("visitor_slots"):
                tft("MSG Bai da het cho|Xin loi quy khach")
                log(f"Từ chối thẻ {uid}: hết chỗ cho khách ({setting('visitor_slots')} chỗ)")
                return
            sid = db.execute("INSERT INTO sessions(kind, plate, card, time_in) VALUES ('visitor', ?, ?, ?)",
                             (plate, uid, now)).lastrowid
            if plate:
                g["used_t"] = g["plate_t"]
            snapshot("in", sid, now, "in")
            tft(f"MSG Moi vao|{plate or 'The ' + uid}")
            open_gate("in", f"khách thẻ {uid}" + (f", biển {plate}" if plate else ""))
            return
        checkout(s, now)


def visitors_inside():
    return db.execute("SELECT COUNT(*) FROM sessions WHERE kind='visitor' AND time_out IS NULL").fetchone()[0]


def checkout(s, now, lost=False, out_plate=None):
    """Tạo khoản chờ thanh toán cho phiên khách s; mất thẻ thì cộng phí phạt.

    out_plate: biển cam cổng ra đọc được. Khác biển lúc vào = có thể lấy nhầm/trộm xe: bắt bảo vệ xác nhận.
    """
    code = f"{config.PAY_PREFIX}{s['id']}"
    fee = calc_fee(s["time_in"], now) + (setting("lost_card_fee") if lost else 0)
    out_plate = out_plate or recent_plate("out", now)
    if out_plate:
        gates["out"]["used_t"] = gates["out"]["plate_t"]
    mismatch = out_plate if s["plate"] and out_plate and out_plate != s["plate"] else None
    paid = pending[code]["paid"] if code in pending else 0  # khách quẹt lại thẻ: giữ số tiền đã chuyển trước đó
    pending[code] = {"session": s["id"], "amount": fee, "paid": paid, "payload": vietqr(fee, code),
                     "card": s["card"], "plate": s["plate"], "t": now, "time_in": s["time_in"], "lost": lost,
                     "mismatch": mismatch, "out_plate": out_plate}
    save_pending(code)
    snapshot("out", s["id"], s["time_in"], "out")
    esp.send(f"QR {fee} {pending[code]['payload']}")
    who = f"thẻ {s['card']}" if s["card"] else f"biển {s['plate']}"
    log(f"Khách {'mất thẻ, ' if lost else ''}{who} ra: chờ thanh toán {fee:,}đ, mã {code}")
    if mismatch:
        log(f"CẢNH BÁO: biển không khớp {code}: vào {s['plate']}, ra {mismatch}. Kiểm tra xe trước khi mở cổng")


def pay_code(content):
    """Mã thanh toán (BX12) trong nội dung chuyển khoản; ngân hàng có thể thêm chữ/khoảng trắng quanh nó."""
    m = re.search(rf"{config.PAY_PREFIX}\s?(\d+)", str(content).upper())
    return m and f"{config.PAY_PREFIX}{m.group(1)}"


def save_pending(code):
    db.execute("INSERT OR REPLACE INTO pending_pay VALUES (?, ?)", (code, json.dumps(pending[code])))


def on_transfer(content, amount, how, at=None, key=None):
    """Tiền vào tài khoản: ghi vào bảng transfers, khớp mã BX của vé đang chờ thì cộng vào vé đó.

    key: mã tham chiếu ngân hàng; webhook và luồng hỏi API cùng thấy một khoản thì chỉ tính 1 lần.
    at: giờ giao dịch (epoch); khoản chuyển trước lúc tạo vé không tự cộng (tiền của lượt khác), để bảo vệ xem.
    Không khớp vé nào (khách gõ sai/xóa nội dung) thì để chờ bảo vệ gán tay trên dashboard.
    """
    now = time.time()
    key = str(key or f"local-{now}")
    if db.execute("SELECT 1 FROM transfers WHERE key=?", (key,)).fetchone():
        return False
    code = pay_code(content)
    p = code and pending.get(code)
    if p and at is not None and at < p["t"] - 120:
        log(f"Khoản {amount:,}đ nội dung {code} chuyển trước lúc tạo vé, không tự cộng. Bảo vệ kiểm tra")
        p = None
    db.execute("INSERT INTO transfers VALUES (?, ?, ?, ?, ?)", (key, at or now, amount, str(content)[:200], code if p else None))
    if p:
        return add_payment(code, amount, how)
    if amount > 0 and pending and (at or now) > now - 3600:
        log(f"CẢNH BÁO: tiền về {amount:,}đ không khớp vé nào (nội dung: {str(content)[:60]}). Bảo vệ gán tay ở ô Thu tiền")
    return False


def add_payment(code, amount, how):
    """Cộng khoản vừa nhận vào vé (khách chuyển thiếu rồi chuyển bù); đủ tiền thì mở cổng."""
    p = pending[code]
    p["paid"] += amount
    save_pending(code)
    if p["paid"] < p["amount"]:
        log(f"{code}: đã nhận {p['paid']:,}đ / {p['amount']:,}đ, còn thiếu {p['amount'] - p['paid']:,}đ, chưa mở cổng")
        return False
    return mark_paid(code, p["paid"], how)


bank = {"on": bool(config.SEPAY_API_TOKEN), "ok": None, "err": ""}  # trạng thái hỏi SePay, hiện trên dashboard


def sepay_get(**params):
    url = f"{config.SEPAY_API_URL}/v2/transactions?{urlencode(params)}"
    # User-Agent riêng: Cloudflare của SePay chặn UA mặc định "Python-urllib" (HTTP 403, error code 1010)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {config.SEPAY_API_TOKEN}",
                                               "User-Agent": "parking-gate/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def sepay_poll():
    """Hỏi SePay giao dịch tiền vào mới (since_id), chỉ khi có xe chờ trả tiền: không cần địa chỉ public như webhook."""
    # mốc = id giao dịch SePay mới nhất đã xem, lưu DB: app tắt/khởi động lại vẫn đọc tiếp được khoản khách trả lúc tắt.
    # Gắn với token: đổi token (tài khoản khác) thì id cũ không còn, SePay trả danh sách rỗng mãi nếu dùng lại.
    kv_key = "sepay_since:" + hashlib.sha256(config.SEPAY_API_TOKEN.encode()).hexdigest()[:8]
    row = db.execute("SELECT v FROM kv WHERE k=?", (kv_key,)).fetchone()
    since = row[0] if row else None
    while True:
        try:
            if since is None:  # lần đầu dùng token này: giao dịch có từ trước không tính
                data = sepay_get(per_page=1, transaction_date_sort="desc")["data"]
                since = data[0]["id"] if data else ""
                db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (kv_key, since))
            elif pending:
                page, last = 1, since
                while True:  # đọc hết các trang rồi mới dời mốc, không thì sót giao dịch (theo tài liệu SePay)
                    q = {"transfer_type": "in", "transaction_date_sort": "asc", "per_page": 100, "page": page}
                    res = sepay_get(**q, **({"since_id": since} if since else {}))
                    for tx in res["data"]:
                        last = tx["id"]
                        at = time.mktime(time.strptime(tx["transaction_date"], "%Y-%m-%d %H:%M:%S"))
                        with lock:
                            on_transfer(tx.get("transaction_content") or "", int(tx.get("amount_in") or 0), "SePay", at,
                                        tx.get("reference_number") or tx["id"])
                    if not res["meta"]["pagination"]["has_more"]:
                        break
                    page += 1
                since = last
                db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (kv_key, since))
            err = ""
        except urllib.error.HTTPError as e:
            err = "Sai SEPAY_API_TOKEN" if e.code == 401 else "SePay báo quá nhiều yêu cầu" if e.code == 429 else f"SePay lỗi {e.code}"
        except (OSError, ValueError, KeyError) as e:  # mất mạng, hết giờ chờ, dữ liệu lạ
            err = f"Không kết nối được SePay ({e.__class__.__name__})"
        if err != bank["err"]:  # chỉ ghi nhật ký khi trạng thái đổi, không spam mỗi 4 giây
            log(f"CẢNH BÁO: {err}. Bảo vệ xác nhận tiền bằng tay" if err else "Đã kết nối SePay: tự mở cổng khi tiền về")
        bank["ok"], bank["err"] = not err, err
        time.sleep(config.SEPAY_POLL_S * (5 if err else 1))


def mark_paid(code, amount=None, how="xác nhận tay"):
    with lock:
        p = pending.get(code)
        if not p:
            return False
        if amount is not None and amount < p["amount"]:
            log(f"{code}: nhận {amount:,}đ, thiếu so với {p['amount']:,}đ, chưa mở cổng")
            return False
        if p["mismatch"] and how == "SePay":  # tiền về nhưng biển không khớp: không tự mở, chờ bảo vệ
            log(f"CẢNH BÁO: {code} đã nhận tiền qua SePay nhưng biển không khớp, chờ bảo vệ xác nhận rồi mới mở cổng")
            return False
        if p["mismatch"]:
            log(f"Bảo vệ đã kiểm tra xe {code} (vào {p['plate']}, ra {p['mismatch']}) và cho ra")
        del pending[code]
        db.execute("DELETE FROM pending_pay WHERE code=?", (code,))
        db.execute("UPDATE sessions SET time_out=?, fee=?, paid=1, plate_out=?, pay_how=? WHERE id=?",
                   (time.time(), p["amount"], p["mismatch"] or p["out_plate"], how, p["session"]))
        esp.send("MSG Da thanh toan|Cam on quy khach")
        open_gate("out", f"{code} đã trả {p['amount']:,}đ ({how})")
        return True


# ---------- Cam ----------

def bad_frame(frame):
    """Khung hỏng do cam USB kẹt: cả khung một màu (màn xanh/đen), hoặc chỉ phần trên có hình còn dưới đen (khung cụt)."""
    small = cv2.cvtColor(cv2.resize(frame, (32, 24), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    rows = small.std(axis=1)  # độ biến thiên từng hàng (ảnh xám: màn xanh thuần không bị tính là "có hình")
    return rows.max() < 3 or (rows[:4].mean() > 6 and rows[-12:].max() < 1.5)


def corrupt_rows(frame):
    """Số hàng xám đều tăm tắp: MJPEG mất dữ liệu trên USB thì libjpeg tô phần thiếu màu xám 128 (sọc xám, mảng xám ở đáy)."""
    s = frame[:, ::16].astype(np.int16)  # 40 điểm mỗi hàng là đủ
    flat = (s.max(axis=1) - s.min(axis=1)).max(axis=1) <= 2  # cả hàng gần như một màu, mọi kênh
    return int((flat & (np.abs(s.mean(axis=(1, 2)) - 128) < 3)).sum())


def reinit_cam(src):
    """Gỡ cam khỏi trạng thái kẹt: mở ở 720p đọc vài khung rồi đóng (đo trên Pi: mở lại 640x480 như cũ không đủ)."""
    c = cv2.VideoCapture(int(src) if str(src).isdigit() else src, cv2.CAP_V4L2)
    c.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    c.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    c.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    for _ in range(5):
        c.read()
    c.release()


def grab_loop(gate, src):
    """Đọc cam liên tục, giữ khung mới nhất (giải mã tối đa CAM_FPS khung/giây). Nén JPEG chỉ khi có người xem.

    Khung hỏng liên tục 3 giây (cam kẹt sau lỗi USB lúc khởi động: màn xanh, khung cụt) thì tự khởi tạo lại cam,
    tối đa 1 lần/phút (cam bị che kín cũng ra khung một màu: không thử lại liên tục).
    """
    g = gates[gate]
    cap, last, bad_since, reinit_t = None, 0.0, 0.0, 0.0
    while True:
        if cap is None:
            if not (str(src).isdigit() or Path(src).exists()):
                g["online"] = False
                time.sleep(2)
                continue
            cap = open_cam(src)
        if not cap.grab():  # cam bị rút/ngắt: mở lại
            cap.release()
            cap = None
            g["online"] = False
            time.sleep(1)
            continue
        now = time.time()
        if now - last < 1 / config.CAM_FPS:
            continue  # grab() chưa giải mã MJPG nên bỏ khung thừa gần như không tốn CPU
        ok, frame = cap.retrieve()
        if not ok:
            continue
        last = now
        # khung hỏng: bỏ, không hiện/đọc biển/chụp lưu (đo trên Pi: cam TOSHIBA có đợt hỏng ~27% số khung)
        if corrupt_rows(frame) >= 4 or bad_frame(frame):  # khung tốt thật đo được 0 hàng, khung hỏng 4-30
            bad_since = bad_since or now
            g["bad"] = now - bad_since > 1
            if now - bad_since > 3 and now - reinit_t > 60:
                log(f"CẢNH BÁO: cam cổng {'vào' if gate == 'in' else 'ra'} ra hình hỏng liên tục (sọc xám / khung cụt / màn một màu), tự khởi tạo lại cam")
                cap.release()
                reinit_cam(src)
                cap, bad_since, reinit_t = None, 0.0, now
            continue
        bad_since, g["bad"] = 0.0, False
        g["online"] = True
        g["frame"], g["seq"] = frame, g["seq"] + 1
        detect_wake.set()
        if not g["viewers"]:
            g["jpg"] = None  # không ai xem: không nén, và người xem sau không thấy khung cũ
            continue
        g["jpg"] = cv2.imencode(".jpg", with_boxes(g, frame, 1), [cv2.IMWRITE_JPEG_QUALITY, 75])[1].tobytes()


def with_boxes(g, frame, max_age):
    """Bản sao khung hình có vẽ khung biển số, nếu kết quả nhận diện còn mới hơn max_age giây."""
    if time.time() - g["boxes_t"] >= max_age:
        return frame
    frame = frame.copy()
    for (x1, y1, x2, y2), text, good in g["boxes"]:
        color = (0, 200, 0) if good else (0, 0, 255)
        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
        cv2.putText(frame, text, (x1, max(y1 - 8, 24)), cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2)
    return frame


def snapshot(gate, sid, t_in, side):
    """Lưu ảnh xe lúc vào/ra làm bằng chứng: photos/<mã phiên>_<giờ vào>_<in|out>.jpg (~40 KB ở 640x480).

    Có giờ vào trong tên: DB mới (đánh số phiên lại từ 1) không nhận nhầm ảnh của phiên cũ cùng số.
    """
    g = gates[gate]
    frame = g["frame"]
    if frame is None or not g["online"]:
        return  # chưa có cam (giả lập trên dashboard): bỏ qua, dashboard hiện "không có ảnh"
    cv2.imwrite(str(PHOTOS / f"{sid}_{int(t_in)}_{side}.jpg"), with_boxes(g, frame, 3), [cv2.IMWRITE_JPEG_QUALITY, 70])


def clean_photos():
    """Xóa ảnh cũ hơn PHOTO_DAYS ngày, kiểm tra mỗi giờ."""
    while True:
        cutoff = time.time() - config.PHOTO_DAYS * 86400
        for f in PHOTOS.glob("*.jpg"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except OSError:
                pass  # file vừa bị xóa/ghi dở: lần sau dọn
        time.sleep(3600)


def detect_loop():
    """Một model dùng chung, 2 cam thay phiên. Cam đứng yên, không có xe thì bỏ qua để cam kia được chạy nhanh."""
    alpr = make_alpr(threads=config.ALPR_THREADS)
    st = {k: {"seq": 0, "ref": None, "ref_t": 0.0, "motion_t": 0.0, "seen_t": 0.0, "det_t": 0.0,
              "voter": Voter(), "times": deque(), "n": 0, "fb_t": 0.0} for k in gates}
    while True:
        detect_wake.wait(1)
        detect_wake.clear()
        for gate, s in st.items():
            g = gates[gate]
            frame, seq = g["frame"], g["seq"]
            now = time.time()
            while s["times"] and now - s["times"][0] > 3:
                s["times"].popleft()
            g["fps"] = len(s["times"]) / 3
            if frame is None or seq == s["seq"]:
                continue
            s["seq"] = seq
            # chuyển động: so ảnh thu nhỏ với ảnh cách đây ~0,5 giây (so khung liền kề thì xe chạy chậm không đủ khác)
            if now - s["ref_t"] >= 0.5:
                small = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA)
                if s["ref"] is not None and cv2.absdiff(small, s["ref"]).mean() > config.MOTION_THRESHOLD:
                    s["motion_t"] = now
                s["ref"], s["ref_t"] = small, now
            g["active"] = now - s["motion_t"] < 3 or now - s["seen_t"] < 5
            if not g["active"] and now - s["det_t"] < 2:  # vẫn kiểm tra 2 giây/lần phòng khi ngưỡng chuyển động sai
                continue
            s["det_t"] = now
            s["times"].append(now)
            boxes, best = [], None
            # detector 384 (biển vuông 2 dòng) chỉ chạy 1/3 số khung không thấy biển, vì nó chậm gấp ~3 lần trên Pi 4;
            # khi nó vừa thấy biển thì dùng liên tục 3 giây cho đủ phiếu chốt biển
            s["n"] += 1
            found = read_plates(alpr, frame, fallback=now - s["fb_t"] < 3 or s["n"] % 3 == 0)
            if alpr.used_fallback:
                s["fb_t"] = now
            for box, raw, plate in found:
                s["seen_t"] = now  # thấy biển (kể cả chưa đọc được chữ): tiếp tục nhận diện liên tục
                if not raw:
                    continue
                boxes.append((box, plate or raw, bool(plate)))
                width = box[2] - box[0]
                if plate and (best is None or width > best[1]):
                    best = (plate, width)  # nhiều biển: lấy biển to nhất = xe gần cam nhất
            g["boxes"], g["boxes_t"] = boxes, now
            confirmed = s["voter"].add(best and best[0])
            if confirmed:
                on_plate(gate, confirmed)


# ---------- Web ----------

def state():
    with lock:
        q = lambda sql, *a: [dict(r) for r in db.execute(sql, a)]  # noqa: E731
        day0 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return {
            "now": time.time(),
            "esp": esp.port if esp.ser else None,
            "price": setting("price_per_hour"),
            "gates": {k: {"online": g["online"], "plate": g["plate"], "plate_t": g["plate_t"],
                          "fps": round(g["fps"], 1), "active": g["active"], "bad": g["bad"]} for k, g in gates.items()},
            "pending": [{"code": k, **v} for k, v in pending.items()],
            "inside": q("SELECT * FROM sessions WHERE time_out IS NULL ORDER BY id DESC"),
            "history": q("SELECT * FROM sessions WHERE time_out IS NOT NULL ORDER BY time_out DESC LIMIT 100"),
            "residents": q("SELECT * FROM residents ORDER BY apartment, plate"),
            "events": q("SELECT * FROM events ORDER BY rowid DESC LIMIT 30"),
            "revenue_today": db.execute("SELECT COALESCE(SUM(fee), 0) FROM sessions WHERE paid=1 AND time_out>=?",
                                        (day0,)).fetchone()[0],
            "auth": bool(AUTH_TOKEN),
            "slots": setting("visitor_slots"),
            "bank": bank,
            "sheet": config.GOOGLE_SHEET_URL,
            "unmatched": q("SELECT key, t, amount, content FROM transfers WHERE code IS NULL AND amount > 0 AND t >= ? "
                           "ORDER BY t DESC LIMIT 10", time.time() - 3600),
            "lost_fee": setting("lost_card_fee"),
            "blacklist": q("SELECT * FROM blacklist ORDER BY t DESC"),
        }


def stats(days):
    """Thống kê `days` ngày gần nhất, tính cả hôm nay. Ngày = 86400s (VN không đổi giờ mùa hè)."""
    day0 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    since = day0 - (days - 1) * 86400
    one = lambda sql, *a: db.execute(sql, a).fetchone()[0]  # noqa: E731
    rows = lambda sql, *a: [dict(r) for r in db.execute(sql, a)]  # noqa: E731
    visitors = one("SELECT COUNT(*) FROM sessions WHERE kind='visitor' AND time_in>=?", since)
    by_day = {r["d"]: r for r in rows(
        "SELECT CAST((time_in - ?) / 86400 AS INTEGER) d, COUNT(*) visits FROM sessions WHERE time_in>=? GROUP BY d", since, since)}
    rev_day = {r["d"]: r["rev"] for r in rows(
        "SELECT CAST((time_out - ?) / 86400 AS INTEGER) d, SUM(fee) rev FROM sessions WHERE paid=1 AND time_out>=? GROUP BY d",
        since, since)}
    return {
        "days": days,
        "revenue": one("SELECT COALESCE(SUM(fee), 0) FROM sessions WHERE paid=1 AND time_out>=?", since),
        "visits": one("SELECT COUNT(*) FROM sessions WHERE time_in>=?", since),
        "residents": one("SELECT COUNT(*) FROM sessions WHERE kind='resident' AND time_in>=?", since),
        "visitors": visitors,
        "inside": one("SELECT COUNT(*) FROM sessions WHERE time_out IS NULL"),
        "avg_minutes": round(one("SELECT COALESCE(AVG(time_out - time_in), 0) FROM sessions WHERE kind='visitor' "
                                 "AND time_out IS NOT NULL AND note IS NULL AND time_in>=?", since) / 60),
        # khách vào mà cam đọc được biển (biển là vé) / tổng khách
        "plate_read": one("SELECT COUNT(*) FROM sessions WHERE kind='visitor' AND plate IS NOT NULL AND time_in>=?", since),
        "mismatch": one("SELECT COUNT(*) FROM sessions WHERE kind='visitor' AND plate IS NOT NULL AND plate_out IS NOT NULL "
                        "AND plate<>plate_out AND time_out>=?", since),
        "voided": one("SELECT COUNT(*) FROM sessions WHERE note LIKE 'Hủy%' AND time_in>=?", since),
        "by_how": rows("SELECT COALESCE(pay_how, 'không rõ') how, COUNT(*) n, SUM(fee) fee FROM sessions "
                       "WHERE paid=1 AND time_out>=? GROUP BY how ORDER BY fee DESC", since),
        "top": rows("SELECT plate, COUNT(*) n, SUM(fee) fee FROM sessions WHERE plate IS NOT NULL AND time_in>=? "
                    "GROUP BY plate ORDER BY n DESC, fee DESC LIMIT 5", since),
        "daily": [{"day": since + i * 86400, "visits": by_day.get(i, {}).get("visits", 0), "revenue": rev_day.get(i) or 0}
                  for i in range(days)],
        "hourly": rows("SELECT CAST(strftime('%H', time_in, 'unixepoch', 'localtime') AS INTEGER) h, COUNT(*) n "
                       "FROM sessions WHERE time_in>=? GROUP BY h", since),
    }


def search(q):
    """Tìm xe theo biển / căn hộ / tên chủ: cư dân khớp (đang trong bãi hay không) và các lượt gửi gần nhất."""
    q = q.strip()[:40]
    if not q:
        return {"residents": [], "sessions": []}
    key = re.sub(r"[^A-Z0-9]", "", q.upper())
    # % và _ người dùng gõ là chữ thường, không phải ký tự đại diện của LIKE (gõ "%%%" từng trả về mọi cư dân)
    like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    klike = f"%{key}%" if key else ""  # không có chữ/số nào: LIKE '' không khớp biển nào
    res = [dict(r) for r in db.execute("SELECT * FROM residents WHERE apartment LIKE ? ESCAPE '\\' OR owner LIKE ? ESCAPE '\\' "
                                       "OR plate LIKE ? ORDER BY apartment, plate LIMIT 50", (like, like, klike))]
    for r in res:
        o = db.execute("SELECT time_in FROM sessions WHERE plate=? AND time_out IS NULL", (r["plate"],)).fetchone()
        r["inside_since"] = o and o[0]
    plates = [r["plate"] for r in res]
    sess = [dict(r) for r in db.execute(
        f"SELECT * FROM sessions WHERE plate LIKE ? OR plate_out LIKE ? OR card LIKE ? "
        f"OR plate IN ({','.join('?' * len(plates)) or 'NULL'}) ORDER BY id DESC LIMIT 50", (klike, klike, klike, *plates))]
    return {"residents": res, "sessions": sess}


def export_csv(days):
    since = time.time() - days * 86400
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Mã phiên", "Loại", "Biển số", "Thẻ", "Giờ vào", "Giờ ra", "Phí (đ)", "Đã trả", "Biển lúc ra", "Biển vào/ra",
                "Xác nhận tiền", "Ghi chú"])
    fmt = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else ""  # noqa: E731
    with lock:
        rows = db.execute("SELECT * FROM sessions WHERE time_in>=? ORDER BY time_in", (since,)).fetchall()
    for r in rows:
        w.writerow([r["id"], "Cư dân" if r["kind"] == "resident" else "Vãng lai", r["plate"] or "", r["card"] or "",
                    fmt(r["time_in"]), fmt(r["time_out"]), r["fee"], "Có" if r["paid"] else "", r["plate_out"] or "",
                    "" if not (r["plate"] and r["plate_out"]) else "Khớp" if r["plate"] == r["plate_out"] else "KHÔNG KHỚP",
                    r["pay_how"] or "", r["note"] or ""])
    return buf.getvalue().encode("utf-8-sig")  # BOM để Excel đọc đúng tiếng Việt


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200, cookie=None):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if cookie is not None:
            self.send_header("Set-Cookie", f"auth={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={30 * 86400 if cookie else 0}")
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        if not AUTH_TOKEN:
            return True
        c = SimpleCookie(self.headers.get("Cookie", "")).get("auth")
        return bool(c) and hmac.compare_digest(c.value, AUTH_TOKEN)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path != "/" and not url.path.startswith("/static/") and not self._authed():
            return self._json({"error": "Cần đăng nhập", "login": True}, 401)
        if url.path == "/api/export.csv":
            d = (parse_qs(url.query).get("days") or ["30"])[0]
            days = min(max(int(d), 1), 3650) if d.isdigit() else 30
            body = export_csv(days)
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="bai-xe-{datetime.now():%Y%m%d}-{days}-ngay.csv"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/":
            body = (HERE / "dashboard.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif re.fullmatch(r"/photo/\d+_\d+_(in|out)\.jpg", url.path):
            f = PHOTOS / url.path[7:]
            if not f.is_file():
                return self.send_error(404)
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "private, max-age=86400")  # ảnh đã chụp không đổi
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path.startswith("/static/"):
            # thư viện QR + font để sẵn trong máy: phòng thi không có Internet vẫn hiện được QR
            name = url.path[8:]
            types = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}
            f = HERE / "static" / name
            if "/" in name or "\\" in name or f.suffix not in types or not f.is_file():
                return self.send_error(404)
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", types[f.suffix])
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/state":
            self._json(state())
        elif url.path == "/api/search":
            with lock:
                self._json(search((parse_qs(url.query).get("q") or [""])[0]))
        elif url.path == "/api/stats":
            d = (parse_qs(url.query).get("days") or ["7"])[0]
            with lock:
                self._json(stats(min(max(int(d), 1), 366) if d.isdigit() else 7))
        elif url.path in ("/cam/in", "/cam/out"):
            gate = url.path[5:]
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=alprframeboundary")
            self.end_headers()
            g = gates[gate]
            with lock:
                g["viewers"] += 1
            sent = None
            try:
                while True:
                    jpg = g["jpg"]
                    if jpg and jpg is not sent:  # chỉ gửi khung mới, không gửi lặp
                        self.wfile.write(b"--alprframeboundary\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
                                         % len(jpg) + jpg + b"\r\n")
                        sent = jpg
                    time.sleep(0.5 / config.CAM_FPS)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
            finally:
                with lock:
                    g["viewers"] -= 1
        else:
            self.send_error(404)

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 65536)) or b"{}")
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return self._json({"error": "Dữ liệu không hợp lệ"}, 400)
        path = self.path

        if path == "/api/login":
            if AUTH_TOKEN and hmac.compare_digest(str(body.get("password", "")).encode(), config.DASHBOARD_PASSWORD.encode()):
                log("Đăng nhập dashboard")
                return self._json({"ok": True}, cookie=AUTH_TOKEN)
            time.sleep(1)  # làm chậm dò mật khẩu
            return self._json({"error": "Sai mật khẩu"}, 401)
        if path == "/api/logout":
            return self._json({"ok": True}, cookie="")
        if path != "/api/sepay" and not self._authed():
            return self._json({"error": "Cần đăng nhập", "login": True}, 401)

        if path == "/api/sepay":
            key = config.SEPAY_API_KEY
            if not key or not hmac.compare_digest(self.headers.get("Authorization", ""), f"Apikey {key}"):
                return self._json({"success": False}, 401)
            if body.get("transferType") == "in":
                with lock:
                    on_transfer(body.get("content", ""), int(body.get("transferAmount") or 0), "SePay",
                                key=body.get("referenceCode") or body.get("id"))
            return self._json({"success": True})

        if path in ("/api/residents", "/api/blacklist"):  # thêm, hoặc sửa khi có old_plate (đổi được cả biển)
            plate, old = normalize(str(body.get("plate", ""))), normalize(str(body.get("old_plate", "")))
            if not plate:
                return self._json({"error": "Biển số không đúng định dạng VN (vd 59X1-123.45)"}, 400)
            table = "residents" if path == "/api/residents" else "blacklist"
            with lock:
                if old != plate and db.execute(f"SELECT 1 FROM {table} WHERE plate=?", (plate,)).fetchone():
                    return self._json({"error": f"Biển {plate} đã có trong danh sách"}, 400)
                if old:
                    db.execute(f"DELETE FROM {table} WHERE plate=?", (old,))
                if table == "residents":
                    db.execute("INSERT INTO residents VALUES (?, ?, ?)",
                               (plate, str(body.get("owner", ""))[:60], str(body.get("apartment", ""))[:20]))
                else:
                    db.execute("INSERT INTO blacklist VALUES (?, ?, ?)", (plate, str(body.get("reason", ""))[:80], time.time()))
            what = "cư dân" if table == "residents" else "biển bị chặn"
            log(f"Sửa {what} {old}" + (f" thành {plate}" if old != plate else "") if old else
                ("Thêm cư dân " if table == "residents" else "Chặn biển ") + plate)
        elif path == "/api/residents/delete":
            with lock:
                db.execute("DELETE FROM residents WHERE plate=?", (str(body.get("plate", "")),))
            log(f"Xóa cư dân {body.get('plate')}")
        elif path == "/api/blacklist/delete":
            with lock:
                db.execute("DELETE FROM blacklist WHERE plate=?", (str(body.get("plate", "")),))
            log(f"Bỏ chặn biển {body.get('plate')}")
        elif path in ("/api/session/update", "/api/session/void"):  # xe đang trong bãi: sửa biển cam đọc sai / hủy lượt
            # len < 10: id cực lớn (10**30) làm SQLite tràn số, request lỗi 500
            sid = str(body.get("id", ""))
            with lock:
                s = sid.isdigit() and len(sid) < 10 and db.execute("SELECT * FROM sessions WHERE id=? AND time_out IS NULL", (int(sid),)).fetchone()
                if not s:
                    return self._json({"error": "Không tìm thấy xe này trong bãi"}, 404)
                code = f"{config.PAY_PREFIX}{s['id']}"
                if path == "/api/session/update":
                    plate = normalize(str(body.get("plate", "")))
                    if not plate:
                        return self._json({"error": "Biển số không đúng định dạng VN (vd 59X1-123.45)"}, 400)
                    if db.execute("SELECT 1 FROM sessions WHERE plate=? AND time_out IS NULL AND id<>?", (plate, s["id"])).fetchone():
                        return self._json({"error": f"Biển {plate} đang có một lượt khác trong bãi"}, 400)
                    db.execute("UPDATE sessions SET plate=? WHERE id=?", (plate, s["id"]))
                    if code in pending:
                        pending[code]["plate"] = plate
                        save_pending(code)
                    log(f"Sửa biển lượt {s['id']}: {s['plate'] or '(không có)'} thành {plate}")
                else:
                    reason = str(body.get("reason", "")).strip()[:80]
                    if len(reason) < 3:
                        return self._json({"error": "Ghi lý do hủy lượt (ít nhất 3 ký tự)"}, 400)
                    db.execute("UPDATE sessions SET time_out=?, fee=0, paid=0, note=? WHERE id=?",
                               (time.time(), "Hủy: " + reason, s["id"]))
                    if pending.pop(code, None):
                        db.execute("DELETE FROM pending_pay WHERE code=?", (code,))
                    log(f"Hủy lượt {s['id']} ({s['plate'] or 'thẻ ' + str(s['card'])}): {reason}")
        elif path == "/api/settings":
            new = {}
            for name, (_, lo, hi) in SETTINGS.items():
                if name in body:
                    v = body[name]
                    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                        return self._json({"error": f"Giá trị {name} phải là số nguyên từ {lo:,} đến {hi:,}"}, 400)
                    new[name] = v
            with lock:
                for name, v in new.items():
                    if v != setting(name):
                        log(f"Đổi cài đặt {name}: {setting(name):,} thành {v:,}")
                        db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", ("set:" + name, str(v)))
        elif path in ("/api/lost", "/api/checkout"):  # checkout: tính tiền tay (cam đọc sai biển, xe không có thẻ)
            sid = str(body.get("id", ""))
            with lock:
                s = sid.isdigit() and len(sid) < 10 and db.execute("SELECT * FROM sessions WHERE id=? AND kind='visitor' AND time_out IS NULL",
                                                 (int(sid),)).fetchone()
                if not s:
                    return self._json({"error": "Không tìm thấy xe khách này trong bãi"}, 404)
                checkout(s, time.time(), lost=path == "/api/lost")
        elif path == "/api/open" and body.get("gate") in ("in", "out"):
            open_gate(body["gate"], "mở tay từ dashboard")
        elif path == "/api/card":
            on_card(str(body.get("uid", "")))
        elif path == "/api/plate" and body.get("gate") in ("in", "out"):
            plate = normalize(str(body.get("plate", "")))
            if not plate:
                return self._json({"error": "Biển số không đúng định dạng"}, 400)
            on_plate(body["gate"], plate)
        elif path == "/api/paid":
            if not mark_paid(str(body.get("code", ""))):
                return self._json({"error": "Không có khoản chờ thanh toán này"}, 404)
        elif path == "/api/assign":  # bảo vệ gán khoản tiền về không ghi đúng nội dung cho một vé đang chờ
            key, code = str(body.get("key", "")), str(body.get("code", ""))
            with lock:
                r = db.execute("SELECT * FROM transfers WHERE key=? AND code IS NULL", (key,)).fetchone()
                if not r or code not in pending:
                    return self._json({"error": "Khoản tiền đã được gán hoặc vé không còn chờ"}, 404)
                db.execute("UPDATE transfers SET code=? WHERE key=?", (code, key))
                log(f"Bảo vệ gán khoản {r['amount']:,}đ (nội dung: {r['content'][:40]}) cho vé {code}")
                add_payment(code, r["amount"], "bảo vệ gán tay")
        else:
            return self._json({"error": "Không có API này"}, 404)
        return self._json({"ok": True})

    def log_message(self, *a):
        pass


assert crc16("123456789") == "29B1"
_ok = cv2.resize(cv2.imread(str(HERE / "anh_test" / "1dong_51G12345.jpg")), (640, 480))  # ảnh cam thật
_cut = np.zeros_like(_ok)
_cut[:60] = _ok[240:300]  # khung cụt: chỉ vài dòng trên có hình, còn lại đen
_dark = (_ok * 0.2).astype(np.uint8)  # cảnh tối (ban đêm) không phải khung hỏng
assert not bad_frame(_ok) and not bad_frame(_dark) and bad_frame(_cut) and bad_frame(np.full((480, 640, 3), (0, 153, 0), np.uint8))
_gray = _ok.copy()
_gray[200:216] = 128  # dải xám 16 hàng: MJPEG mất dữ liệu
assert corrupt_rows(_gray) >= 4 and corrupt_rows(_ok) < 4 and corrupt_rows(_dark) < 4
assert calc_fee(0, 1) == calc_fee(0, 3600) == setting("price_per_hour")
assert calc_fee(0, 3601) == 2 * setting("price_per_hour")
assert pay_code("BX12") == "BX12" and pay_code("NGUYEN VAN A ck bx 7 FT24113") == "BX7"
assert pay_code("MBVCB.123.BX305.CT tu 0123") == "BX305" and not pay_code("chuyen tien an trua")

if __name__ == "__main__":
    esp = Esp()
    cv2.setNumThreads(1)  # resize/nén JPEG của OpenCV không tranh nhân CPU với model nhận diện
    for gate, src in (("in", config.CAM_IN), ("out", config.CAM_OUT)):
        threading.Thread(target=grab_loop, args=(gate, src), daemon=True).start()
    threading.Thread(target=detect_loop, daemon=True).start()
    threading.Thread(target=clean_photos, daemon=True).start()
    if config.SEPAY_API_TOKEN:
        threading.Thread(target=sepay_poll, daemon=True).start()
    log("Khởi động hệ thống")
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
