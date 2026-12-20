// ESP32-S3 dual-core PPG recorder: MAX30102 + OLED 128x32 + microSD + button deep-sleep wake
// 1
//   CORE 1 : MAX30102 acquisition only. Raw samples go straight into RAM (nothing slow can disturb it).
//   CORE 0 : OLED task (recording status / battery) and storage task (writes the CSV AFTER recording).
//   MAX30102 is on I2C bus 0 (Wire), OLED on I2C bus 1 (Wire1): the two never wait for each other.
//
// Data safety: the whole recording lives in RAM. After recording the CSV is written to the SD card,
// read back and verified (size + line count). On failure it re-mounts the SD card and rewrites the
// file from RAM (3 tries); if the SD card still fails it saves to internal flash instead.
// If Wi-Fi/server is unavailable the CSV simply stays stored and is retried at the next wake.
// Startup recovers flash CSVs to SD with byte-for-byte verification, then uploads pending files.
//
// Libraries: SparkFun MAX3010x, Adafruit SSD1306, Adafruit GFX.  Board: ESP32S3 Dev Module, USB CDC On Boot = Enabled
// NOTE: written without access to hardware - test it against the USB logger before collecting real data.
#include <Arduino.h>
#include <Wire.h>
#include <SPI.h>
#include <FS.h>
#include <SD.h>
#include <LittleFS.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <errno.h>
#include <atomic>
#include <vector>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include "MAX30105.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "driver/rtc_io.h"
#include "config.h"

// A native USB host sends data frames; a power-only charger needs a VBUS divider.
#ifndef PIN_USB_SENSE
#define PIN_USB_SENSE -1
#endif
#if PIN_USB_SENSE >= 0
static_assert(PIN_USB_SENSE <= 21 && PIN_USB_SENSE != PIN_BTN, "Use a free RTC GPIO for USB sense");
#elif ARDUINO_USB_MODE
#include "driver/usb_serial_jtag.h"
#else
#include "USB.h"
#endif

// defaults, so an older config.h still compiles
#ifndef SD_SPI_HZ
#define SD_SPI_HZ 1000000          // conservative starting speed; retries step down further
#endif
#ifndef START_ON_SECOND_PRESS
#define START_ON_SECOND_PRESS 1    // 1 = click wakes, 2nd click starts recording; 0 = auto-start when finger is stable
#endif
#ifndef MAX_REC_SECONDS
#define MAX_REC_SECONDS 90         // RAM buffer size (8 bytes per sample)
#endif
#ifndef FLASH_FALLBACK
#define FLASH_FALLBACK 1           // save to internal flash if the SD card fails
#endif

static_assert(REC_SECONDS <= MAX_REC_SECONDS, "REC_SECONDS must be <= MAX_REC_SECONDS");
#define MAX_ADDR       0x57
#define MAX_SAMPLES    ((uint32_t)MAX_REC_SECONDS * SAMPLE_RATE_HZ)
#define TARGET_SAMPLES ((uint32_t)((REC_SECONDS > 0) ? REC_SECONDS : MAX_REC_SECONDS) * SAMPLE_RATE_HZ)

Adafruit_SSD1306 display(128, 32, &Wire1, -1, 400000UL, 400000UL);
MAX30105 sensor;

// ---------------- the recording (RAM) ----------------
static uint32_t redBuf[MAX_SAMPLES];
static uint32_t irBuf[MAX_SAMPLES];
std::atomic<uint32_t> nPub{0};              // samples published to core 0 (written by core 1 only)

// ---------------- storage task (core 0) ----------------
enum { SD_IDLE, SD_SAVE_REQ, SD_SAVING, SD_DONE, SD_FAIL };
std::atomic<int> sdState{SD_IDLE};
char savePath[32];
uint32_t nFinal = 0, metaElapsed = 0, metaLost = 0, metaSat = 0, metaLow = 0;
volatile int saveWhere = 0;                  // 0 = not saved, 1 = SD card, 2 = internal flash
volatile size_t savedBytes = 0;
bool sdOk = false, flashOk = false;

// ---------------- UI ----------------
enum { UI_MSG, UI_REC, UI_PROGRESS, UI_OFF, UI_SPLASH };
SemaphoreHandle_t uiMtx = nullptr;
TaskHandle_t oledTask = nullptr;
std::atomic<int> transferPct{0};
volatile int uiMode = UI_MSG;
char uiLine[4][24];
std::atomic<bool> displayOffDone{false};
volatile int battPct = -1;
int battMv = 0;

// ---------------- core-1 only ----------------
uint32_t nRec = 0, satCount = 0, lowCount = 0, lostFifo = 0, i2cErrors = 0, lastIr = 0, maxGapUs = 0;
bool recording = false, sensorReady = false;

// ============================ helpers ============================
void ui(int mode, const char* a = "", const char* b = "", const char* c = "", const char* d = "") {
  if (!uiMtx) return;
  xSemaphoreTake(uiMtx, portMAX_DELAY);
  const char* L[4] = {a, b, c, d};
  for (int i = 0; i < 4; i++) { strncpy(uiLine[i], L[i], sizeof(uiLine[i]) - 1); uiLine[i][sizeof(uiLine[i]) - 1] = 0; }
  if (mode == UI_PROGRESS) transferPct = 0;
  uiMode = mode;
  xSemaphoreGive(uiMtx);
  if (mode == UI_PROGRESS && oledTask) xTaskNotifyGive(oledTask);
}

void finishProgress() {
  transferPct = 100;
  delay(350);  // Keep the completed bar visible before the next screen or file.
}

int readBatteryMv() {
  uint32_t s = 0;
  for (int i = 0; i < 16; i++) { s += analogReadMilliVolts(PIN_VBAT); delay(2); }
  return (int)((s / 16.0f) * VBAT_DIVIDER);
}
int batteryPercent(int mv) {
  static const int t[][2] = {{4200,100},{4100,90},{4000,80},{3900,65},{3800,45},{3700,25},{3600,10},{3500,5},{3300,0}};
  if (mv >= 4200) return 100;
  for (int i = 0; i < 8; i++)
    if (mv >= t[i + 1][0])
      return t[i + 1][1] + (mv - t[i + 1][0]) * (t[i][1] - t[i + 1][1]) / (t[i][0] - t[i + 1][0]);
  return 0;
}
void updateBattery() {
  battMv = readBatteryMv();
  battPct = (battMv < 2500) ? -1 : batteryPercent(battMv);   // unknown voltage does not imply USB
}

bool stopPressed() {
  static uint32_t lowSince = 0;
  if (digitalRead(PIN_BTN) == LOW) { if (!lowSince) lowSince = millis(); else if (millis() - lowSince > 60) return true; }
  else lowSince = 0;
  return false;
}

bool usbPresent() {
#if PIN_USB_SENSE >= 0
  return digitalRead(PIN_USB_SENSE) == HIGH;
#elif ARDUINO_USB_MODE
  return usb_serial_jtag_is_connected();  // No need to open Serial Monitor.
#else
  return static_cast<bool>(USB);          // TinyUSB mounted by host
#endif
}

// ============================ CORE 0: OLED task ============================
void drawBatteryText() {
  char s[10];
  if (usbPresent()) snprintf(s, sizeof(s), "Charging");
  else if (battPct < 0) snprintf(s, sizeof(s), "--");
  else snprintf(s, sizeof(s), "%d%%", (int)battPct);
  display.setCursor(128 - (int)strlen(s) * 6, 0);
  display.print(s);
}

void displayTask(void*) {
  bool screenOff = false;
  for (;;) {
    int mode; char L[4][24];
    xSemaphoreTake(uiMtx, portMAX_DELAY);
    mode = uiMode; memcpy(L, uiLine, sizeof(L));
    int pct = transferPct.load();
    xSemaphoreGive(uiMtx);

    if (mode == UI_OFF) {
      if (!screenOff) {
        display.ssd1306_command(SSD1306_DISPLAYOFF);
        screenOff = true;
      }
      displayOffDone = true;
      // Keep the display off until another UI mode is requested.
      vTaskDelay(pdMS_TO_TICKS(20));
      continue;
    }

    display.clearDisplay();
    display.setTextSize(1);
    display.setTextColor(SSD1306_WHITE);
    if (mode == UI_SPLASH) {
      // Two centered lines at 2x size fit the 128x32 display.
      display.setTextSize(2);
      display.setCursor(46, 0);
      display.print("PPG");
      display.setCursor(16, 16);
      display.print("Recorder");
    } else if (mode == UI_REC) {
      uint32_t h = nPub.load(std::memory_order_acquire);
      uint32_t sec = h / SAMPLE_RATE_HZ;
      display.setCursor(0, 0);
      display.print("RECORDING");
      drawBatteryText();
      display.setCursor(0, 12);
      if (REC_SECONDS > 0) display.printf("%lus / %ds", (unsigned long)sec, REC_SECONDS);
      else display.printf("%lus", (unsigned long)sec);
      display.setCursor(0, 24);
      display.printf("%lu samples", (unsigned long)h);
    } else if (mode == UI_PROGRESS) {
      display.setCursor(0, 0);
      display.print(L[0]);
      drawBatteryText();
      display.setCursor(0, 11);
      L[1][21] = 0;  // Keep long filenames on one line.
      display.print(L[1]);
      display.drawRect(0, 22, 100, 10, SSD1306_WHITE);
      if (pct > 0) display.fillRect(2, 24, (96 * pct + 50) / 100, 6, SSD1306_WHITE);
      display.setCursor(104, 23);
      display.printf("%3d%%", pct);
    } else {
      for (int i = 0; i < 4; i++) { display.setCursor(0, i * 8); display.print(L[i]); }
      drawBatteryText();
    }
    display.display();
    if (screenOff) {
      display.ssd1306_command(SSD1306_DISPLAYON);
      screenOff = false;
      displayOffDone = false;
    }
    ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(mode == UI_PROGRESS ? 80 : 500));
  }
}

// ============================ SD mount (retries + slower fallback) ============================
uint32_t sdMountedHz = 0;
bool mountSD(uint32_t maxHz = SD_SPI_HZ) {
  const uint32_t startHz = maxHz < 1000000UL ? maxHz : 1000000UL;
  const uint32_t hz[3] = {startHz, startHz < 400000U ? startHz : 400000U, 100000};
  for (int i = 0; i < 3; i++) {
    if (i > 0) delay(200);
    SPI.begin(PIN_SD_SCK, PIN_SD_MISO, PIN_SD_MOSI, PIN_SD_CS);
    if (SD.begin(PIN_SD_CS, SPI, hz[i]) && SD.cardType() != CARD_NONE) {
      sdMountedHz = hz[i];
      SD.mkdir("/rec"); SD.mkdir("/sent");
      Serial.printf("SD OK at %lu Hz, type %d, size %lu MB\n", (unsigned long)hz[i], (int)SD.cardType(),
                    (unsigned long)(SD.cardSize() / (1024 * 1024)));
      return true;
    }
    Serial.printf("SD not ready at %lu Hz (try %d/3)\n", (unsigned long)hz[i], i + 1);
    SD.end(); SPI.end();  // Leave a clean bus even if the last attempt returned CARD_NONE.
  }
  return false;
}

// ============================ CORE 0: storage task (CSV from RAM -> SD / flash) ============================
// Flush each 512-byte application block. This also exposes buffered write failures
// earlier; close + reopen verification is still required before declaring success.
bool writeCsv(fs::FS& fs, const char* path, size_t* bytesOut) {
  *bytesOut = 0;
  File f = fs.open(path, FILE_WRITE);
  if (!f) { Serial.printf("  cannot create %s (errno=%d)\n", path, errno); return false; }
  uint8_t block[512];
  size_t used = 0, accepted = 0;
  uint32_t rows = 0;
  auto flushBlock = [&]() -> bool {
    if (!used) return true;
    errno = 0;
    size_t written = f.write(block, used);
    int writeErrno = errno;
    errno = 0;
    f.flush();
    int flushErrno = errno;
    if (written != used || writeErrno || flushErrno || f.getWriteError()) {
      Serial.printf("  write failed: offset=%lu requested=%lu returned=%lu errno=%d flushErrno=%d error=%d\n",
                    (unsigned long)accepted, (unsigned long)used, (unsigned long)written,
                    writeErrno, flushErrno, f.getWriteError());
      return false;
    }
    accepted += written;
    // Writing occupies 0-90%; reserve the rest for read-back and rename.
    if (nFinal) transferPct = 90UL * rows / nFinal;
    used = 0;
    vTaskDelay(1);
    return true;
  };
  auto append = [&](const char* data, size_t len) -> bool {
    while (len) {
      size_t take = sizeof(block) - used;
      if (take > len) take = len;
      memcpy(block + used, data, take);
      used += take; data += take; len -= take;
      if (used == sizeof(block) && !flushBlock()) return false;
    }
    return true;
  };
  const char* hdr = "host_time,idx,red,ir\n";
  bool ok = append(hdr, strlen(hdr));
  for (uint32_t i = 0; ok && i < nFinal; i++) {
    unsigned long tms = (unsigned long)((uint64_t)i * 1000ULL / SAMPLE_RATE_HZ);
    char row[80];
    int len = snprintf(row, sizeof(row), "%lu.%03lu,%lu,%lu,%lu\n",
                       tms / 1000, tms % 1000, (unsigned long)i,
                       (unsigned long)redBuf[i], (unsigned long)irBuf[i]);
    ok = len > 0 && (size_t)len < sizeof(row) && append(row, (size_t)len);
    if (ok) rows++;
  }
  if (ok) ok = flushBlock();
  f.close();
  *bytesOut = accepted;
  return ok;
}

bool verifyCsv(fs::FS& fs, const char* path, size_t expectedBytes, uint32_t expectedLines) {
  File c = fs.open(path, FILE_READ);
  if (!c) { Serial.println("  verify: cannot reopen"); return false; }
  size_t sz = c.size();
  uint32_t lines = 0; uint8_t b[512]; size_t r;
  if (sz == expectedBytes && sz > 0) {
    transferPct = 90;
    size_t checked = 0;
    while ((r = c.read(b, sizeof(b))) > 0) {
      for (size_t i = 0; i < r; i++) if (b[i] == '\n') lines++;
      checked += r;
      transferPct = checked >= sz ? 99 : 90 + 10 * checked / sz;
    }
  }
  c.close();
  Serial.printf("  verify: onDisk=%lu expected=%lu lines=%lu expected=%lu\n", (unsigned long)sz,
                (unsigned long)expectedBytes, (unsigned long)lines, (unsigned long)expectedLines);
  return sz == expectedBytes && lines == expectedLines;
}

bool saveOnFs(fs::FS& fs, bool isSd, const char* tag) {
  String tempPath = String(savePath) + ".part";
  for (int a = 0; a < 3; a++) {
    if (isSd && a > 0) {
      ui(UI_MSG, "Saving...", savePath + 5, "SD slower retry");
      uint32_t retryHz = sdMountedHz > 400000UL ? 400000UL : 100000UL;
      SD.end(); SPI.end(); delay(300);
      sdOk = mountSD(retryHz);
      if (!sdOk) continue;
    }
    if (!fs.exists("/rec") && !fs.mkdir("/rec")) {
      Serial.printf("%s: cannot create /rec\n", tag); continue;
    }
    // Never overwrite an existing recording, even if the sequence counter was reset.
    if (fs.exists(savePath)) {
      Serial.printf("%s: refusing to overwrite %s\n", tag, savePath); return false;
    }
    if (fs.exists(tempPath) && !fs.remove(tempPath)) {
      Serial.printf("%s: cannot clear partial file\n", tag); continue;
    }
    ui(UI_PROGRESS, isSd ? "Saving SD" : "Saving FLASH", savePath + 5);
    size_t bytes = 0;
    bool ok = writeCsv(fs, tempPath.c_str(), &bytes) &&
              verifyCsv(fs, tempPath.c_str(), bytes, nFinal + 1);
    bool verified = ok;
    if (ok) {
      ok = fs.rename(tempPath, savePath);
      if (!ok) Serial.printf("%s: rename failed; verified data remains in %s\n", tag, tempPath.c_str());
    } else if (fs.exists(tempPath) && !fs.remove(tempPath)) {
      Serial.printf("%s: partial file remains at %s (not uploaded)\n", tag, tempPath.c_str());
    }
    Serial.printf("%s save try %d -> %s\n", tag, a + 1, ok ? "OK" : "FAILED");
    if (ok) { savedBytes = bytes; return true; }
    // Preserve verified data if only the rename failed.
    if (verified) return false;
  }
  return false;
}

void storageTask(void*) {
  for (;;) {
    if (sdState.load() == SD_SAVE_REQ) {
      sdState = SD_SAVING;
      saveWhere = 0;
      if (!sdOk) {
        ui(UI_MSG, "Retrying SD", savePath + 5);
        sdOk = mountSD();
      }
      if (sdOk && saveOnFs(SD, true, "SD")) saveWhere = 1;
#if FLASH_FALLBACK
      else if (flashOk) { ui(UI_MSG, "SD failed", "saving to FLASH", savePath + 5); if (saveOnFs(LittleFS, false, "FLASH")) saveWhere = 2; }
#endif
      if (saveWhere) {                                          // small sidecar used for the upload headers
        String mp = String(savePath).substring(0, strlen(savePath) - 4) + ".meta";
        File m = (saveWhere == 1) ? SD.open(mp, FILE_WRITE) : LittleFS.open(mp, FILE_WRITE);
        if (m) { m.printf("%lu %lu %lu %lu %lu", (unsigned long)nFinal, (unsigned long)metaElapsed, (unsigned long)metaLost,
                          (unsigned long)metaSat, (unsigned long)metaLow); m.close(); }
      }
      sdState = saveWhere ? SD_DONE : SD_FAIL;
    }
    vTaskDelay(pdMS_TO_TICKS(20));
  }
}

// ============================ CORE 1: MAX30102 acquisition ============================
inline void pushSample(uint32_t red, uint32_t ir) {
  lastIr = ir;
  if (!recording || nRec >= TARGET_SAMPLES) return;
  redBuf[nRec] = red; irBuf[nRec] = ir;
  nRec++;
  nPub.store(nRec, std::memory_order_release);
  if (ir >= SAT_IR) satCount++;
  if (ir < FINGER_MIN_IR) lowCount++;
}

// Reads the FIFO directly (SparkFun's own 4-sample buffer can overwrite samples at 200 Hz). OVF counter = real loss.
void pollSensor() {
  Wire.beginTransmission(MAX_ADDR); Wire.write(0x04);
  if (Wire.endTransmission(false) != 0) { i2cErrors++; return; }
  if (Wire.requestFrom((int)MAX_ADDR, (int)3) != 3) { i2cErrors++; return; }
  uint8_t wr = Wire.read() & 0x1F, ovf = Wire.read() & 0x1F, rd = Wire.read() & 0x1F;
  int n = ovf ? 32 : ((wr - rd) & 0x1F);
  if (ovf && recording) lostFifo += ovf;
  while (n > 0) {
    int chunk = n > 20 ? 20 : n;
    Wire.beginTransmission(MAX_ADDR); Wire.write(0x07);
    if (Wire.endTransmission(false) != 0) { i2cErrors++; return; }
    int bytes = chunk * 6;
    if (Wire.requestFrom((int)MAX_ADDR, bytes) != bytes) { i2cErrors++; while (Wire.available()) Wire.read(); return; }
    for (int i = 0; i < chunk; i++) {
      uint8_t b[6];
      for (int j = 0; j < 6; j++) b[j] = Wire.read();
      uint32_t red = (((uint32_t)b[0] << 16) | ((uint32_t)b[1] << 8) | b[2]) & 0x3FFFF;
      uint32_t ir  = (((uint32_t)b[3] << 16) | ((uint32_t)b[4] << 8) | b[5]) & 0x3FFFF;
      pushSample(red, ir);
    }
    n -= chunk;
  }
}

// ============================ sleep ============================
void goSleep() {
  if (sensorReady) sensor.shutDown();
  SD.end(); SPI.end();
  WiFi.mode(WIFI_OFF);
  // Keep the result or error visible on USB. Ignore brief gaps in USB frames.
  uint32_t lastUsb = millis();
  bool sawUsb = false;
  while (true) {
    if (usbPresent()) {
      sawUsb = true;
      lastUsb = millis();
    } else if (digitalRead(PIN_BTN) == HIGH && (!sawUsb || millis() - lastUsb >= 5000)) {
      break;
    }
    delay(20);
  }
  displayOffDone = false;
  ui(UI_OFF);
  for (int i = 0; i < 50 && !displayOffDone; i++) delay(10);
  rtc_gpio_pullup_en((gpio_num_t)PIN_BTN);
  rtc_gpio_pulldown_dis((gpio_num_t)PIN_BTN);
  esp_sleep_enable_ext0_wakeup((gpio_num_t)PIN_BTN, 0);
#if PIN_USB_SENSE >= 0
  esp_sleep_enable_ext1_wakeup_io(1ULL << PIN_USB_SENSE, ESP_EXT1_WAKEUP_ANY_HIGH);
#endif
  Serial.println("sleep"); Serial.flush();
  esp_deep_sleep_start();
}

// last resort: nothing could be stored, print the CSV on USB serial so it can be captured
void dumpToSerial() {
  Serial.println("CSV_BEGIN");
  Serial.println("host_time,idx,red,ir");
  for (uint32_t i = 0; i < nFinal; i++) {
    unsigned long tms = (unsigned long)((uint64_t)i * 1000ULL / SAMPLE_RATE_HZ);
    Serial.printf("%lu.%03lu,%lu,%lu,%lu\n", tms / 1000, tms % 1000, (unsigned long)i, (unsigned long)redBuf[i], (unsigned long)irBuf[i]);
  }
  Serial.println("CSV_END");
}

// ============================ upload (stored files -> server) ============================
bool wifiConnect() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  uint32_t t = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t < 15000) delay(100);
  return WiFi.status() == WL_CONNECTED;
}

std::vector<String> listCsv(fs::FS& fs) {
  std::vector<String> v;
  File dir = fs.open("/rec");
  if (!dir) return v;
  File e = dir.openNextFile();
  while (e) {
    String n = e.name();
    int s = n.lastIndexOf('/'); if (s >= 0) n = n.substring(s + 1);
    if (!e.isDirectory() && n.endsWith(".csv")) v.push_back("/rec/" + n);
    e = dir.openNextFile();
  }
  dir.close();
  return v;
}

// Compare reopened files, including every byte; never discard flash on size alone.
bool flashMatchesSd(const String& source, const String& destination) {
  File src = LittleFS.open(source, FILE_READ);
  File dst = SD.open(destination, FILE_READ);
  if (!src || !dst || src.isDirectory() || dst.isDirectory() || src.size() != dst.size()) return false;
  size_t remaining = src.size();
  uint8_t a[512], b[512];
  while (remaining) {
    size_t count = remaining < sizeof(a) ? remaining : sizeof(a);
    if (src.read(a, count) != count || dst.read(b, count) != count || memcmp(a, b, count)) return false;
    remaining -= count;
    delay(1);
  }
  return true;
}

bool copyFlashFileToSd(const String& path) {
  // An interrupted previous recovery may already have committed this file.
  if (SD.exists(path)) return flashMatchesSd(path, path);
  String temp = path + ".recover.part";
  if (SD.exists(temp) && !SD.remove(temp)) return false;
  File src = LittleFS.open(path, FILE_READ);
  if (!src || src.isDirectory()) return false;
  File dst = SD.open(temp, FILE_WRITE);
  if (!dst) return false;
  const size_t total = src.size();
  size_t copied = 0;
  uint8_t block[512];
  bool ok = true;
  while (copied < total) {
    size_t count = total - copied < sizeof(block) ? total - copied : sizeof(block);
    if (src.read(block, count) != count || dst.write(block, count) != count) { ok = false; break; }
    copied += count;
    transferPct = 90ULL * copied / total;
    delay(1);
  }
  dst.flush();
  ok = ok && !dst.getWriteError();
  src.close(); dst.close();
  ok = ok && flashMatchesSd(path, temp);
  if (!ok) { SD.remove(temp); return false; }
  // Only complete, verified files get a name visible to the uploader.
  return SD.rename(temp, path);
}

void recoverFlashToSd() {
  if (!flashOk || !sdOk) return;
  for (const auto& path : listCsv(LittleFS)) {
    String meta = path.substring(0, path.length() - 4) + ".meta";
    // Preserve both recordings if a filename has been reused for different data.
    if (SD.exists(path) && !flashMatchesSd(path, path)) {
      Serial.printf("recovery conflict: %s; flash retained\n", path.c_str());
      continue;
    }
    ui(UI_PROGRESS, "Flash to SD", path.c_str() + 5);
    // Commit metadata first so a reset cannot expose a CSV without its sidecar.
    bool ok = !LittleFS.exists(meta) || copyFlashFileToSd(meta);
    if (ok) ok = copyFlashFileToSd(path);
    if (ok) {
      // Keep metadata if removing the flash CSV fails, so retry remains possible.
      if (LittleFS.remove(path)) LittleFS.remove(meta);
      finishProgress();
    }
    Serial.printf("recover %s -> %s\n", path.c_str(), ok ? "SD verified" : "failed; flash retained");
    if (!ok) { ui(UI_MSG, "SD copy failed", "Kept in FLASH"); delay(1500); }
  }
}

// HTTPClient checks available() between socket writes. Keep File's buffered
// reads and count only chunks already handed to the network client.
class UploadFile : public File {
  const size_t total;
public:
  explicit UploadFile(const File& file) : File(file), total(file.size()) {}

  int available() override {
    int remaining = File::available();
    if (total && remaining >= 0 && (size_t)remaining <= total) {
      transferPct = remaining ? 100ULL * (total - remaining) / total : 99;
    }
    return remaining;
  }
};

int uploadOne(fs::FS& fs, bool isSd, const String& csvPath) {
  String base = csvPath.substring(0, csvPath.length() - 4);
  unsigned long smp = 0, elapsed = 0, lost = 0, sat = 0, low = 0;
  File m = fs.open(base + ".meta", FILE_READ);
  if (m) { String s = m.readString(); m.close(); sscanf(s.c_str(), "%lu %lu %lu %lu %lu", &smp, &elapsed, &lost, &sat, &low); }
  UploadFile f(fs.open(csvPath, FILE_READ));
  if (!f) return -1;
  if (f.size() <= strlen("host_time,idx,red,ir\n")) {
    Serial.printf("skip empty/header-only CSV: %s\n", csvPath.c_str());
    f.close(); return -1;
  }
  String name = csvPath.substring(csvPath.lastIndexOf('/') + 1);
  HTTPClient http; WiFiClientSecure sec; WiFiClient plain;
  if (String(SERVER_URL).startsWith("https")) { sec.setInsecure(); http.begin(sec, SERVER_URL); }   // TODO: setCACert() for real use
  else http.begin(plain, SERVER_URL);
  http.setTimeout(20000);
  http.addHeader("Content-Type", "text/csv");
  http.addHeader("X-Api-Key", API_KEY);
  http.addHeader("X-Filename", name);
  http.addHeader("X-Device-Id", WiFi.macAddress());
  http.addHeader("X-Samples", String(smp));
  http.addHeader("X-Elapsed-Ms", String(elapsed));
  http.addHeader("X-Lost", String(lost));
  http.addHeader("X-Saturated", String(sat));
  http.addHeader("X-Low-Signal", String(low));
  http.addHeader("X-Rate-Hz", String(SAMPLE_RATE_HZ));
  ui(UI_PROGRESS, "Uploading", name.c_str());
  int code = http.sendRequest("POST", &f, f.size());
  http.end(); f.close();
  if (code >= 200 && code < 300) {                              // only a 2xx answer lets the device forget a file
    if (isSd && KEEP_AFTER_UPLOAD) { fs.rename(csvPath, "/sent/" + name); fs.rename(base + ".meta", "/sent/" + name.substring(0, name.length() - 4) + ".meta"); }
    else { fs.remove(csvPath); fs.remove(base + ".meta"); }
    finishProgress();
  }
  return code;
}

// returns number of files still stored (not uploaded), -1 = no Wi-Fi, 0 = nothing left
int uploadPending(int* uploaded) {
  *uploaded = 0;
  std::vector<String> sdFiles, flFiles;
  if (sdOk) sdFiles = listCsv(SD);
  if (flashOk) flFiles = listCsv(LittleFS);
  if (sdFiles.empty() && flFiles.empty()) return 0;
  ui(UI_MSG, "Wi-Fi...");
  if (!wifiConnect()) { WiFi.mode(WIFI_OFF); return -1; }
  int left = 0;
  for (auto& p : sdFiles) {
    int code = uploadOne(SD, true, p);
    Serial.printf("upload SD %s -> %d\n", p.c_str(), code);
    if (code >= 200 && code < 300) (*uploaded)++; else left++;
  }
  for (auto& p : flFiles) {
    int code = uploadOne(LittleFS, false, p);
    Serial.printf("upload FLASH %s -> %d\n", p.c_str(), code);
    if (code >= 200 && code < 300) (*uploaded)++; else left++;
  }
  WiFi.disconnect(true); WiFi.mode(WIFI_OFF);
  return left;
}

// ============================ main flow (runs on core 1) ============================
void setup() {
  Serial.begin(115200);
  Serial.printf("main/sensor flow on core %d\n", xPortGetCoreID());
  pinMode(PIN_BTN, INPUT_PULLUP);
#if PIN_USB_SENSE >= 0
  rtc_gpio_deinit((gpio_num_t)PIN_USB_SENSE);
  pinMode(PIN_USB_SENSE, INPUT);  // external voltage divider, active high
#endif
  Wire.begin(PIN_SENS_SDA, PIN_SENS_SCL);  Wire.setClock(400000);    // MAX30102 only
  Wire1.begin(PIN_OLED_SDA, PIN_OLED_SCL); Wire1.setClock(400000);   // OLED only
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_VBAT, ADC_11db);
  uiMtx = xSemaphoreCreateMutex();

  if (!display.begin(SSD1306_SWITCHCAPVCC, 0x3C)) { Serial.println("OLED not found"); delay(2000); goSleep(); }
  xTaskCreatePinnedToCore(displayTask, "oled", 6144, nullptr, 2, &oledTask, CORE_IO);
  xTaskCreatePinnedToCore(storageTask, "store", 8192, nullptr, 3, nullptr, CORE_IO);

  updateBattery();
  if (battPct >= 0 && battMv < LOW_BATT_MV) { ui(UI_MSG, "LOW BATTERY", "Charge me"); delay(3000); goSleep(); }
  ui(UI_SPLASH); delay(800);

  sdOk = mountSD();
#if FLASH_FALLBACK
  flashOk = LittleFS.begin(false);
  if (flashOk) LittleFS.mkdir("/rec");
#endif
  if (!sdOk && !flashOk) { ui(UI_MSG, "NO STORAGE", "SD mount failed", "Cannot save recording"); delay(5000); goSleep(); }
  if (sdOk) { ui(UI_MSG, "SD ready", "Recording to SD card"); delay(1500); }
  else { ui(UI_MSG, "SD card", "not ready", "Connect to charging", "to save data to SD"); delay(2500); }

  // Recover and upload old recordings before waiting for a new recording.
  recoverFlashToSd();
  if (UPLOAD_ENABLED) {
    int uploaded = 0;
    int left = uploadPending(&uploaded);
    if (left == -1) ui(UI_MSG, "No Wi-Fi", "Pending files kept");
    else if (left > 0) ui(UI_MSG, "Upload failed", "Pending files kept");
    else if (uploaded > 0) {
      char count[24]; snprintf(count, sizeof(count), "%d file(s) uploaded", uploaded);
      ui(UI_MSG, "Upload done", count);
    }
    if (left != 0 || uploaded > 0) delay(2000);
    updateBattery();
    if (battPct >= 0 && battMv < LOW_BATT_MV) { ui(UI_MSG, "LOW BATTERY", "Charge me"); delay(3000); goSleep(); }
  }

  sensorReady = sensor.begin(Wire, I2C_SPEED_FAST);
  if (!sensorReady) { ui(UI_MSG, "Sensor ERROR", "check wiring"); delay(3000); goSleep(); }
  // Preserve waveform detail: no on-chip averaging, 411 us / 18-bit samples.
  // Keep red+IR FIFO layout for CSV compatibility; analysis uses the raw IR column.
  sensor.setup(LED_BRIGHTNESS, 1 /*sampleAverage*/, 2 /*red+IR*/,
               SAMPLE_RATE_HZ, 411 /*pulseWidth us*/, 16384 /*adcRange*/);
  sensor.clearFIFO();

  while (digitalRead(PIN_BTN) == LOW) delay(10);            // wake press must be released first

  // ---- ready: finger check, then start (2nd click, or automatically) ----
  uint32_t lastActive = millis(), lastUi = 0;
#if !START_ON_SECOND_PRESS
  uint32_t okSince = 0;
#endif
  while (true) {
    pollSensor();                                           // keeps lastIr fresh
    bool fingerOk = (lastIr >= FINGER_MIN_IR && lastIr < SAT_IR);
    uint32_t now = millis();
    if (usbPresent() || fingerOk) lastActive = now;
    else if (now - lastActive >= 5000) goSleep();
    if (now - lastUi > 150) {
      lastUi = now;
      char l2[24]; snprintf(l2, sizeof(l2), "IR %lu", (unsigned long)lastIr);
      const char* l3 = lastIr >= SAT_IR ? "TOO BRIGHT" : (lastIr < FINGER_MIN_IR ? "no finger" : "finger OK");
#if START_ON_SECOND_PRESS
      ui(UI_MSG, fingerOk ? "BTN to start" : "Place finger", l2, l3);
#else
      ui(UI_MSG, "Place finger", l2, l3);
#endif
    }
#if START_ON_SECOND_PRESS
    if (stopPressed()) {
      while (digitalRead(PIN_BTN) == LOW) delay(10);        // wait for release
      if (fingerOk) break;
    }
#else
    if (fingerOk) { if (!okSince) okSince = now; if (now - okSince > 2000) break; }
    else okSince = 0;
#endif
    delay(3);
  }

  // ---- file number (flash write: done now, never during recording) ----
  Preferences prefs; prefs.begin("ppg", false);
  uint32_t seq = prefs.getUInt("seq", 0) + 1; prefs.putUInt("seq", seq); prefs.end();
  snprintf(savePath, sizeof(savePath), "/rec/r%04lu.csv", (unsigned long)seq);

  // ---- record: core 1 does nothing but this loop; samples go to RAM ----
  nRec = 0; nPub.store(0); satCount = lowCount = lostFifo = i2cErrors = maxGapUs = 0;
  sensor.clearFIFO();
  ui(UI_REC);
  recording = true;
  int64_t tStart = esp_timer_get_time();
  uint32_t lastPollUs = 0;
  bool byButton = false;
  while (true) {
    pollSensor();
    uint32_t nowUs = micros();
    if (lastPollUs) { uint32_t g = nowUs - lastPollUs; if (g > maxGapUs) maxGapUs = g; }
    lastPollUs = nowUs;
    if (nRec >= TARGET_SAMPLES) break;
    if (stopPressed()) { byButton = true; break; }
    delay(2);
  }
  recording = false;
  uint32_t elapsedMs = (uint32_t)((esp_timer_get_time() - tStart) / 1000);
  sensor.shutDown();

  // ---- store (core 0): write, verify, retry, fall back to flash ----
  nFinal = nRec; metaElapsed = elapsedMs; metaLost = lostFifo + i2cErrors; metaSat = satCount; metaLow = lowCount;
  Serial.printf("samples=%lu elapsed=%lums fifoLost=%lu i2cErr=%lu maxPollGap=%lums sat=%lu low=%lu byButton=%d\n",
                (unsigned long)nRec, (unsigned long)elapsedMs, (unsigned long)lostFifo, (unsigned long)i2cErrors,
                (unsigned long)(maxGapUs / 1000), (unsigned long)satCount, (unsigned long)lowCount, byButton);
  ui(UI_MSG, "Saving...", savePath + 5);
  sdState = SD_SAVE_REQ;
  // Do not unmount storage or sleep while the writer still owns the recording.
  while (sdState.load() != SD_DONE && sdState.load() != SD_FAIL) delay(10);
  if (sdState.load() != SD_DONE) {
    ui(UI_MSG, "SAVE FAILED", "dumping to USB", "serial");
    dumpToSerial();
    delay(4000); goSleep();
  }
  finishProgress();
  Serial.printf("saved %s on %s, %lu bytes\n", savePath, saveWhere == 1 ? "SD" : "FLASH", (unsigned long)savedBytes);

  // ---- upload (the CSV is already safely stored; failure here loses nothing) ----
  int up = 0, left = -2;
  if (UPLOAD_ENABLED) left = uploadPending(&up);
  updateBattery();

  char l2[24], l3[24], l4[24];
  snprintf(l2, sizeof(l2), "%lu smp lost %lu", (unsigned long)nFinal, (unsigned long)metaLost);
  snprintf(l3, sizeof(l3), "sat %lu lowIR %lu", (unsigned long)satCount, (unsigned long)lowCount);
  if (left == 0)       snprintf(l4, sizeof(l4), "Uploaded OK (%d)", up);
  else if (left == -1) snprintf(l4, sizeof(l4), "No WiFi: kept %s", saveWhere == 1 ? "SD" : "FLASH");
  else if (left > 0)   snprintf(l4, sizeof(l4), "Upload fail: kept");
  else                 snprintf(l4, sizeof(l4), "%s %s", saveWhere == 1 ? "SD" : "FLASH", savePath + 5);
  ui(UI_MSG, saveWhere == 1 ? "DONE (SD)" : "DONE (FLASH)", l2, l3, l4);
  delay(7000);
  goSleep();
}

void loop() {}
