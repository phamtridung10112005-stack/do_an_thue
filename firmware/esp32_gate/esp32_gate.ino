/*
  ESP32 điều khiển cổng bãi đỗ xe. Pi là đầu não, ESP32 chỉ làm theo lệnh qua USB serial 115200.
  Không có màn hình: QR thanh toán hiện trên dashboard của Pi.

  Lệnh Pi -> ESP32 (mỗi lệnh một dòng):
    OPEN IN | OPEN OUT        mở barie (quay từ từ ~0,9 s), tự đóng sau OPEN_MS
    (các lệnh khác như QR, MSG được bỏ qua)
  ESP32 -> Pi:
    READY                     vừa khởi động
    BOOT <lý do>              vì sao khởi động: BROWNOUT, EXT, POWERON, PANIC...
    RFID OK | RFID LOI        đầu đọc RC522 có trả lời không (lúc khởi động, và mỗi khi đổi trạng thái)
    CARD <UID hex>            có thẻ RFID quẹt

  Đấu nối RFID RC522 -> ESP32 DevKit:
    SDA(SS) -> 5    SCK -> 18    MOSI -> 23    MISO -> 19
    RST     -> 22   GND -> GND   3.3V -> 3V3 (KHÔNG cắm 5V)   IRQ bỏ trống
  Servo: tín hiệu cổng vào 13, cổng ra 14; nguồn 5V RIÊNG (>=2A), nối chung GND với ESP32.

  Thư viện (Library Manager): MFRC522, ESP32Servo
*/
#include <SPI.h>
#include <MFRC522.h>
#include <ESP32Servo.h>

#define RFID_SS 5
#define RFID_RST 22
#define SERVO_IN_PIN 13
#define SERVO_OUT_PIN 14

// chỉnh theo cách lắp cần barie. KHÔNG để 0: xung 500 µs vượt điểm chặn cơ khí của servo,
// servo đâm vào đó giật cục rồi gồng mãi, hút dòng kẹt làm sụt nguồn, ESP32 reset (đo được trên Pi 4)
const int ANGLE_CLOSED = 10;
const int ANGLE_OPEN = 100;
const unsigned long OPEN_MS = 5000;
const unsigned long CARD_REPEAT_MS = 3000;  // cùng thẻ để lâu trên đầu đọc chỉ báo 1 lần
// Quay từ từ: lệnh nhảy thẳng 90° làm servo hút dòng đỉnh lớn, sụt nguồn 5V, ESP32 tự reset (đo được trên Pi 4).
// 1° mỗi 10 ms = 90° trong ~0,9 s. Vẫn sụt nguồn thì tăng STEP_MS; tốt nhất là cấp nguồn 5V riêng cho servo.
const int STEP_DEG = 1;
const unsigned long STEP_MS = 10;

MFRC522 rfid(RFID_SS, RFID_RST);
Servo servoIn, servoOut;

unsigned long inCloseAt = 0, outCloseAt = 0, lastCardAt = 0, lastStepAt = 0;
int posIn = ANGLE_CLOSED, posOut = ANGLE_CLOSED, targetIn = ANGLE_CLOSED, targetOut = ANGLE_CLOSED;
String lastCard, line;

// tiến một bước từ pos về target, ghi ra servo nếu có đổi
void stepServo(Servo &s, int &pos, int target) {
  if (pos == target) return;
  pos += (target > pos) ? min(STEP_DEG, target - pos) : -min(STEP_DEG, pos - target);
  s.write(pos);
}

void handle(String cmd) {
  cmd.trim();
  if (cmd == "OPEN IN") {
    targetIn = ANGLE_OPEN;
    inCloseAt = millis() + OPEN_MS;
  } else if (cmd == "OPEN OUT") {
    targetOut = ANGLE_OPEN;
    outCloseAt = millis() + OPEN_MS;
  }
}

// RC522 chạy lâu có lúc "đơ": vẫn trả lời thanh ghi nhưng không dò thẻ nữa, chỉ khởi tạo lại mới hết (gặp thật trên bãi).
// Không có thẻ trong RFID_REINIT_MS thì khởi tạo lại (~50 ms); mỗi RFID_CHECK_MS kiểm tra chip còn trả lời không.
const unsigned long RFID_REINIT_MS = 60000, RFID_CHECK_MS = 10000;
unsigned long rfidInitAt = 0, rfidCheckAt = 0;
bool rfidOk = true;

void initRfid() {
  rfid.PCD_Init();
  rfid.PCD_SetAntennaGain(rfid.RxGain_max);  // độ nhạy cao nhất: đưa thẻ hơi xa vẫn nhận
  rfidInitAt = millis();
}

void setup() {
  Serial.begin(115200);
  SPI.begin();
  initRfid();
  servoIn.attach(SERVO_IN_PIN, 500, 2400);
  servoOut.attach(SERVO_OUT_PIN, 500, 2400);
  servoIn.write(ANGLE_CLOSED);
  servoOut.write(ANGLE_CLOSED);
  Serial.println("READY");
  // lý do khởi động lại: BROWNOUT = sụt nguồn; EXT = chân EN (nút reset hoặc DTR/RTS khi mở cổng serial); POWERON = cắm điện
  esp_reset_reason_t r = esp_reset_reason();
  Serial.println(String("BOOT ") + (r == ESP_RST_BROWNOUT ? "BROWNOUT" : r == ESP_RST_EXT ? "EXT" :
                 r == ESP_RST_POWERON ? "POWERON" : r == ESP_RST_PANIC ? "PANIC" : r == ESP_RST_SW ? "SW" : String((int)r)));
  // 0x91/0x92 = chip MFRC522 thật; 0x00/0xFF = không thấy đầu đọc (sai dây hoặc thiếu nguồn)
  byte v = rfid.PCD_ReadRegister(MFRC522::VersionReg);
  rfidOk = !(v == 0x00 || v == 0xFF);
  Serial.println(rfidOk ? "RFID OK" : "RFID LOI");
}

void loop() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n') {
      handle(line);
      line = "";
    } else if (line.length() < 300) {
      line += c;
    }
  }

  unsigned long now = millis();
  if (inCloseAt && (long)(now - inCloseAt) >= 0) { targetIn = ANGLE_CLOSED; inCloseAt = 0; }
  if (outCloseAt && (long)(now - outCloseAt) >= 0) { targetOut = ANGLE_CLOSED; outCloseAt = 0; }
  if (now - lastStepAt >= STEP_MS) {
    lastStepAt = now;
    stepServo(servoIn, posIn, targetIn);
    stepServo(servoOut, posOut, targetOut);
  }

  if (now - rfidCheckAt >= RFID_CHECK_MS) {
    rfidCheckAt = now;
    byte v = rfid.PCD_ReadRegister(MFRC522::VersionReg);
    bool ok = !(v == 0x00 || v == 0xFF);
    if (ok != rfidOk) Serial.println(ok ? "RFID OK" : "RFID LOI");  // chỉ báo khi đổi trạng thái
    rfidOk = ok;
    if (!ok || (now - rfidInitAt >= RFID_REINIT_MS && now - lastCardAt >= RFID_REINIT_MS)) initRfid();
  }

  if (rfid.PICC_IsNewCardPresent() && rfid.PICC_ReadCardSerial()) {
    String uid;
    for (byte i = 0; i < rfid.uid.size; i++) {
      if (rfid.uid.uidByte[i] < 0x10) uid += '0';
      uid += String(rfid.uid.uidByte[i], HEX);
    }
    uid.toUpperCase();
    rfid.PICC_HaltA();
    if (uid != lastCard || now - lastCardAt > CARD_REPEAT_MS) {
      Serial.println("CARD " + uid);
      lastCard = uid;
    }
    lastCardAt = now;
  }
}
