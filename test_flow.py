"""Kiểm tra toàn bộ luồng bãi xe qua API, không cần phần cứng.
Chạy khi app.py đang chạy với DB trống: python test_flow.py [http://ip:8000]"""
import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"


def post(path, data, headers=None):
    req = urllib.request.Request(BASE + path, json.dumps(data).encode(), {"Content-Type": "application/json", **(headers or {})})
    try:
        return urllib.request.urlopen(req).status
    except urllib.error.HTTPError as e:
        return e.code


def state():
    return json.load(urllib.request.urlopen(BASE + "/api/state"))


from app import crc16  # noqa: E402

assert post("/api/residents", {"plate": "59-X1 123.45", "owner": "Test", "apartment": "A101"}) == 200
assert post("/api/residents", {"plate": "khong-phai-bien"}) == 400
assert [r["plate"] for r in state()["residents"]] == ["59X112345"]

# cư dân vào: tự mở, 1 phiên; đọc lại trong thời gian chờ không mở lần nữa
assert post("/api/plate", {"gate": "in", "plate": "59X112345"}) == 200
assert post("/api/plate", {"gate": "in", "plate": "59X112345"}) == 200
inside = state()["inside"]
assert len(inside) == 1 and inside[0]["kind"] == "resident", inside
# cư dân ra: đóng phiên, miễn phí
assert post("/api/plate", {"gate": "out", "plate": "59X112345"}) == 200
s = state()
assert not s["inside"] and s["history"][0]["fee"] == 0

# khách: biển là vé, cam đọc biển lạ là tự vào (chưa có thẻ); quẹt thẻ ngay sau thì gắn thẻ vào đúng phiên đó
assert post("/api/plate", {"gate": "in", "plate": "51G99999"}) == 200
inside = state()["inside"]
assert len(inside) == 1 and inside[0]["plate"] == "51G99999" and inside[0]["card"] is None, inside
assert post("/api/card", {"uid": "a1b2c3d4"}) == 200
inside = state()["inside"]
assert len(inside) == 1 and inside[0]["card"] == "A1B2C3D4" and inside[0]["plate"] == "51G99999", inside

# khách ra: quẹt lại -> chờ thanh toán, QR đúng số tiền và CRC
assert post("/api/card", {"uid": "A1B2C3D4"}) == 200
p = state()["pending"][0]
assert p["amount"] == state()["price"] and p["code"].endswith(str(inside[0]["id"]))
assert f"54{len(str(p['amount'])):02d}{p['amount']}" in p["payload"] and p["code"] in p["payload"]
assert crc16(p["payload"][:-4]) == p["payload"][-4:]
assert state()["inside"], "chưa trả tiền thì xe vẫn trong bãi"

# webhook sai khóa bị từ chối; xác nhận tay thì mở cổng, ghi doanh thu
assert post("/api/sepay", {"content": p["code"], "transferAmount": 999999, "transferType": "in"}) == 401
assert post("/api/paid", {"code": p["code"]}) == 200
s = state()
assert not s["inside"] and not s["pending"] and s["revenue_today"] == p["amount"]
assert post("/api/paid", {"code": p["code"]}) == 404

# biển bị chặn: cam đọc không mở, quẹt thẻ cũng không vào
assert post("/api/blacklist", {"plate": "30A-123.45", "reason": "test"}) == 200
assert post("/api/plate", {"gate": "in", "plate": "30A12345"}) == 200
assert post("/api/card", {"uid": "BEEF0001"}) == 200
assert not state()["inside"]
assert post("/api/blacklist/delete", {"plate": "30A12345"}) == 200

# mất thẻ: thu tiền gửi + phí phạt, trả xong mới ra
assert post("/api/card", {"uid": "BEEF0001"}) == 200
s = state()
sid = s["inside"][0]["id"]
assert s["inside"][0]["plate"] == "30A12345"
assert post("/api/lost", {"id": sid}) == 200
p = state()["pending"][0]
assert p["lost"] and p["amount"] == s["price"] + s["lost_fee"], p
assert post("/api/paid", {"code": p["code"]}) == 200
assert post("/api/lost", {"id": sid}) == 404

# biển vừa gắn cho thẻ BEEF0001 không được gắn tiếp cho thẻ quẹt sau
assert post("/api/card", {"uid": "BEEF0002"}) == 200
x = [r for r in state()["inside"] if r["card"] == "BEEF0002"][0]
assert x["plate"] is None, x
assert post("/api/card", {"uid": "BEEF0002"}) == 200
assert post("/api/paid", {"code": state()["pending"][0]["code"]}) == 200


def pend(plate):
    return [p for p in state()["pending"] if p["plate"] == plate][0]


# biển là vé: vào và ra chỉ bằng biển, biển khớp thì không cảnh báo
assert post("/api/plate", {"gate": "in", "plate": "60A11111"}) == 200
x = [r for r in state()["inside"] if r["plate"] == "60A11111"]
assert len(x) == 1 and x[0]["card"] is None, x
assert post("/api/plate", {"gate": "out", "plate": "60A11111"}) == 200
p = pend("60A11111")
assert not p["mismatch"] and p["amount"] == state()["price"], p
assert post("/api/paid", {"code": p["code"]}) == 200

# cổng ra đọc lệch 1 ký tự: vẫn tìm ra phiên nhưng bắt bảo vệ xác nhận
assert post("/api/plate", {"gate": "in", "plate": "60A22222"}) == 200
assert post("/api/plate", {"gate": "out", "plate": "60A22228"}) == 200
p = pend("60A22222")
assert p["mismatch"] == "60A22228", p
assert post("/api/paid", {"code": p["code"]}) == 200

# quẹt thẻ ra mà cam cổng ra thấy biển khác biển lúc vào: báo không khớp (chống lấy nhầm/trộm xe)
assert post("/api/plate", {"gate": "in", "plate": "60A33333"}) == 200
assert post("/api/card", {"uid": "CAFE0001"}) == 200
assert [r for r in state()["inside"] if r["plate"] == "60A33333"][0]["card"] == "CAFE0001"
assert post("/api/plate", {"gate": "out", "plate": "70B44444"}) == 200  # xe không có phiên nào
assert post("/api/card", {"uid": "CAFE0001"}) == 200
p = pend("60A33333")
assert p["mismatch"] == "70B44444", p
assert post("/api/paid", {"code": p["code"]}) == 200
assert any(e["msg"].startswith("CẢNH BÁO: biển không khớp") for e in state()["events"])

# tính tiền tay (cam không đọc được biển ở cổng ra, khách không có thẻ)
assert post("/api/plate", {"gate": "in", "plate": "60A55555"}) == 200
sid = [r for r in state()["inside"] if r["plate"] == "60A55555"][0]["id"]
assert post("/api/checkout", {"id": sid}) == 200
p = pend("60A55555")
assert not p["lost"] and not p["mismatch"], p
assert post("/api/paid", {"code": p["code"]}) == 200

# ảnh xe: chỉ có khi cam đang chạy (trên Pi); máy không có cam thì bỏ qua
h = [x for x in state()["history"] if x["plate"] == "60A11111"][0]
for side in ("in", "out"):
    try:
        urllib.request.urlopen(f"{BASE}/photo/{h['id']}_{int(h['time_in'])}_{side}.jpg")
        print("ảnh", side, "có")
    except urllib.error.HTTPError:
        print("ảnh", side, "không có (cam chưa chạy)")

# biển lúc ra được lưu để so với biển lúc vào (tab Lượt ra, CSV)
out = {x["plate"]: x["plate_out"] for x in state()["history"] if x["kind"] == "visitor"}
assert out["60A11111"] == "60A11111" and out["60A22222"] == "60A22228" and out["60A33333"] == "70B44444", out

# cài đặt giá trên dashboard: giá trị sai bị từ chối, giá mới áp dụng ngay cho vé tiếp theo
for bad in ({"price_per_hour": 0}, {"price_per_hour": -5000}, {"price_per_hour": "7000"}, {"visitor_slots": True},
            {"lost_card_fee": 10 ** 9}):
    assert post("/api/settings", bad) == 400, bad
assert post("/api/settings", {"price_per_hour": 7000, "lost_card_fee": 60000, "visitor_slots": 40}) == 200
assert state()["price"] == 7000 and state()["lost_fee"] == 60000
assert post("/api/plate", {"gate": "in", "plate": "63A77777"}) == 200
assert post("/api/plate", {"gate": "out", "plate": "63A77777"}) == 200
p = pend("63A77777")
assert p["amount"] == 7000, p
assert post("/api/paid", {"code": p["code"]}) == 200
assert post("/api/settings", {"price_per_hour": 5000, "lost_card_fee": 50000}) == 200

# sửa biển xe đang trong bãi (cam đọc sai), không cho trùng biển đang trong bãi; hủy lượt phải có lý do
assert post("/api/plate", {"gate": "in", "plate": "62A12345"}) == 200
sid = [r for r in state()["inside"] if r["plate"] == "62A12345"][0]["id"]
assert post("/api/session/update", {"id": sid, "plate": "khong-phai-bien"}) == 400
assert post("/api/session/update", {"id": sid, "plate": "62A-123.46"}) == 200
assert [r for r in state()["inside"] if r["id"] == sid][0]["plate"] == "62A12346"
assert post("/api/session/void", {"id": sid, "reason": "x"}) == 400
assert post("/api/session/void", {"id": sid, "reason": "xe quay đầu"}) == 200
assert not [r for r in state()["inside"] if r["id"] == sid]
assert post("/api/session/void", {"id": sid, "reason": "xe quay đầu"}) == 404
h = [x for x in state()["history"] if x["id"] == sid][0]
assert h["note"] == "Hủy: xe quay đầu" and h["fee"] == 0 and not h["paid"], h

# sửa cư dân (đổi chủ, căn hộ, cả biển), không cho trùng biển; sửa lý do chặn biển
assert post("/api/residents", {"plate": "88A88888", "owner": "B", "apartment": "B2"}) == 200
assert post("/api/residents", {"plate": "88A88888", "owner": "C", "apartment": "C3", "old_plate": "59X112345"}) == 400
assert post("/api/residents", {"plate": "59X1-123.45", "owner": "Nguyễn Văn A", "apartment": "A1203", "old_plate": "59X112345"}) == 200
assert post("/api/residents", {"plate": "88A88889", "owner": "B", "apartment": "B2", "old_plate": "88A88888"}) == 200
r = {x["plate"]: x for x in state()["residents"]}
assert r["59X112345"]["apartment"] == "A1203" and "88A88889" in r and "88A88888" not in r, r
assert post("/api/blacklist", {"plate": "31A11111", "reason": "nợ phí"}) == 200
assert post("/api/blacklist", {"plate": "31A11111", "reason": "nợ phí tháng 11", "old_plate": "31A11111"}) == 200
assert [b for b in state()["blacklist"] if b["plate"] == "31A11111"][0]["reason"] == "nợ phí tháng 11"

# tìm xe: theo đuôi biển, theo căn hộ (có trong bãi hay không)
f = json.load(urllib.request.urlopen(BASE + "/api/search?q=11111"))
assert any(x["plate"] == "60A11111" and x["time_out"] for x in f["sessions"]), f
f = json.load(urllib.request.urlopen(BASE + "/api/search?q=a1203"))
assert [x["plate"] for x in f["residents"]] == ["59X112345"] and f["residents"][0]["inside_since"] is None, f
assert post("/api/plate", {"gate": "in", "plate": "88A88889"}) == 200  # cư dân mới vào (59X vừa ra, còn trong thời gian chờ)
f = json.load(urllib.request.urlopen(BASE + "/api/search?q=b2"))
assert f["residents"][0]["plate"] == "88A88889" and f["residents"][0]["inside_since"], f
assert json.load(urllib.request.urlopen(BASE + "/api/search?q=%25%25%25"))["residents"] == []  # ký tự lạ không lỗi

# xuất CSV và thống kê
csv = urllib.request.urlopen(BASE + "/api/export.csv?days=1").read().decode("utf-8-sig")
assert "30A12345" in csv and "59X112345" in csv, csv
assert "Biển lúc ra" in csv and "KHÔNG KHỚP" in csv and ",60A11111,Khớp" in csv, csv
assert "Hủy: xe quay đầu" in csv and "xác nhận tay" in csv, csv
s = state()
t = json.load(urllib.request.urlopen(BASE + "/api/stats?days=1"))
assert t["visits"] == 11 and t["revenue"] == s["revenue_today"] and t["voided"] == 1 and t["mismatch"] >= 2, t
assert t["daily"][-1]["revenue"] == s["revenue_today"] and len(json.load(urllib.request.urlopen(BASE + "/api/stats?days=30"))["daily"]) == 30
assert json.load(urllib.request.urlopen(BASE + "/api/stats?days=abc"))["days"] == 7
print("OK: toàn bộ luồng cư dân + khách vãng lai + chặn biển + mất thẻ + CSV đúng")
print("QR mẫu:", p["payload"])
