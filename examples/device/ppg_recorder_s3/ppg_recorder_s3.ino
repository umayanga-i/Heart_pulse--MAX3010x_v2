// ESP32-S3 dual-core PPG recorder: MAX30102 + OLED 128x32 + microSD + button deep-sleep wake
//
//   CORE 1 : MAX30102 acquisition only (reads the FIFO, pushes raw samples into a shared ring buffer)
//   CORE 0 : SD writer task (ring -> CSV on SD) and OLED task (ring -> waveform/HR). Wi-Fi stack is here too.
//   MAX30102 is on I2C bus 0 (Wire), OLED on I2C bus 1 (Wire1): the two never wait for each other.
//
// Libraries: SparkFun MAX3010x, Adafruit SSD1306, Adafruit GFX.  Board: ESP32S3 Dev Module, USB CDC On Boot = Enabled
// NOTE: written without access to hardware - test it against the USB logger before collecting real data.
#include <Arduino.h>
#include <Wire.h>
#include <SPI.h>
#include <FS.h>
#include <SD.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <atomic>
#include <vector>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include "MAX30105.h"
#include "heartRate.h"
#include "esp_sleep.h"
#include "esp_timer.h"
#include "driver/rtc_io.h"
#include "config.h"

#define MAX_ADDR     0x57
#define TARGET_SAMPLES ((uint32_t)REC_SECONDS * SAMPLE_RATE_HZ)

Adafruit_SSD1306 display(128, 32, &Wire1, -1, 400000UL, 400000UL);
MAX30105 sensor;
SPIClass sdSPI(FSPI);

// ---------------- shared between cores ----------------
static uint32_t ringRed[RING_SIZE];
static uint32_t ringIr[RING_SIZE];
std::atomic<uint32_t> ringHead{0};          // total samples pushed (written by core 1 only)
std::atomic<bool> dispResetReq{false};
std::atomic<bool> sdStopReq{false};
enum { SD_IDLE, SD_OPENING, SD_RUNNING, SD_CLOSED, SD_FAILED };
std::atomic<int> sdState{SD_IDLE};
char sdPath[40];
volatile uint32_t sdRows = 0, sdLostRows = 0;
volatile bool sdBytesOk = false;

enum { UI_MSG, UI_REC, UI_OFF };
SemaphoreHandle_t uiMtx = nullptr;
volatile int uiMode = UI_MSG;
char uiLine[4][24];
volatile bool displayOffDone = false;
volatile int battPct = -1;
int battMv = 0;

// ---------------- core-1 only ----------------
uint32_t headLocal = 0, satCount = 0, lowCount = 0, lostFifo = 0, i2cErrors = 0, lastIr = 0;
bool recording = false;

// ============================ helpers ============================
void ui(int mode, const char* a = "", const char* b = "", const char* c = "", const char* d = "") {
  if (!uiMtx) return;
  xSemaphoreTake(uiMtx, portMAX_DELAY);
  const char* L[4] = {a, b, c, d};
  for (int i = 0; i < 4; i++) { strncpy(uiLine[i], L[i], sizeof(uiLine[i]) - 1); uiLine[i][sizeof(uiLine[i]) - 1] = 0; }
  uiMode = mode;
  xSemaphoreGive(uiMtx);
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
  battPct = (battMv < 2500) ? -1 : batteryPercent(battMv);   // no divider/battery = shows "USB"
}

bool stopPressed() {
  static uint32_t lowSince = 0;
  if (digitalRead(PIN_BTN) == LOW) { if (!lowSince) lowSince = millis(); else if (millis() - lowSince > 60) return true; }
  else lowSince = 0;
  return false;
}

// ============================ CORE 0: OLED task ============================
static float wv[128];
static int wpos = 0, wfilled = 0, bpmShown = 0, ivCount = 0;
static uint32_t dispTail = 0, ivals[4];
static int32_t lastBeatIdx = -1;
static float lpv = 0; static bool lpInit = false;

void dispResetState() {
  dispTail = 0; wpos = 0; wfilled = 0; bpmShown = 0; ivCount = 0; lastBeatIdx = -1; lpInit = false;
}

void dispFeed(uint32_t idx, uint32_t ir) {
  if (!lpInit) { lpv = (float)ir; lpInit = true; }
  lpv += ((float)ir - lpv) * 0.25f;
  if (idx % WAVE_DEC == 0) { wv[wpos] = lpv; wpos = (wpos + 1) & 127; if (wfilled < 128) wfilled++; }
  if (idx % BEAT_DEC == 0 && checkForBeat((long)ir) && idx > 3UL * SAMPLE_RATE_HZ) {   // ignore filter start-up
    if (lastBeatIdx >= 0) {
      uint32_t ms = (uint32_t)((uint64_t)(idx - lastBeatIdx) * 1000 / SAMPLE_RATE_HZ);   // sensor-clock interval
      if (ms > 330 && ms < 1500) {
        ivals[ivCount & 3] = ms; ivCount++;
        int n = ivCount < 4 ? ivCount : 4; uint32_t sum = 0;
        for (int i = 0; i < n; i++) sum += ivals[i];
        bpmShown = (int)(60000UL * n / sum);
      }
    }
    lastBeatIdx = (int32_t)idx;
  }
}

void drawBatteryText() {
  char s[8];
  if (battPct < 0) snprintf(s, sizeof(s), "USB"); else snprintf(s, sizeof(s), "%d%%", (int)battPct);
  display.setCursor(128 - (int)strlen(s) * 6, 0);
  display.print(s);
}

void drawWave() {
  int n = wfilled;
  if (n < 8) { display.setCursor(0, 16); display.print("collecting..."); return; }
  float v[128];
  for (int i = 0; i < n; i++) v[i] = wv[(wpos - n + i) & 127];          // oldest -> newest
  // remove slow drift (finger settling) with a linear fit over the visible window
  float sx = 0, sy = 0, sxx = 0, sxy = 0;
  for (int i = 0; i < n; i++) { sx += i; sy += v[i]; sxx += (float)i * i; sxy += i * v[i]; }
  float den = n * sxx - sx * sx;
  float slope = den != 0 ? (n * sxy - sx * sy) / den : 0, icpt = (sy - slope * sx) / n;
  float mn = 1e9f, mx = -1e9f;
  for (int i = 0; i < n; i++) { v[i] = -(v[i] - (icpt + slope * i)); if (v[i] < mn) mn = v[i]; if (v[i] > mx) mx = v[i]; }
  float rng = mx - mn; if (rng < 60.0f) rng = 60.0f;
  int x0 = 128 - n, py = -1;
  for (int i = 0; i < n; i++) {
    int y = 30 - (int)((v[i] - mn) / rng * 20.0f);
    if (y < 10) y = 10;
    if (y > 31) y = 31;
    if (py >= 0) display.drawLine(x0 + i - 1, py, x0 + i, y, SSD1306_WHITE);
    py = y;
  }
}

void displayTask(void*) {
  for (;;) {
    int mode; char L[4][24];
    xSemaphoreTake(uiMtx, portMAX_DELAY);
    mode = uiMode; memcpy(L, uiLine, sizeof(L));
    xSemaphoreGive(uiMtx);

    if (mode == UI_OFF) {
      display.clearDisplay(); display.display();
      display.ssd1306_command(SSD1306_DISPLAYOFF);
      displayOffDone = true;
      vTaskDelay(portMAX_DELAY);
    }
    if (dispResetReq.exchange(false)) dispResetState();

    display.clearDisplay();
    display.setTextSize(1);
    display.setTextColor(SSD1306_WHITE);
    if (mode == UI_REC) {
      uint32_t h = ringHead.load(std::memory_order_acquire);
      if (h - dispTail > RING_SIZE - 64) dispTail = h - (RING_SIZE - 64);
      while (dispTail != h) { uint32_t i = dispTail & (RING_SIZE - 1); dispFeed(dispTail, ringIr[i]); dispTail++; }
      uint32_t sec = h / SAMPLE_RATE_HZ;
      display.setCursor(0, 0);
      if (REC_SECONDS > 0) { if (bpmShown > 0) display.printf("HR%3d %2lus/%d", bpmShown, (unsigned long)sec, REC_SECONDS);
                             else display.printf("HR -- %2lus/%d", (unsigned long)sec, REC_SECONDS); }
      else                 { if (bpmShown > 0) display.printf("HR%3d %lus", bpmShown, (unsigned long)sec);
                             else display.printf("HR -- %lus", (unsigned long)sec); }
      drawBatteryText();
      drawWave();
    } else {
      for (int i = 0; i < 4; i++) { display.setCursor(0, i * 8); display.print(L[i]); }
      drawBatteryText();
    }
    display.display();
    vTaskDelay(pdMS_TO_TICKS(60));
  }
}

// ============================ CORE 0: SD writer task ============================
void sdTask(void*) {
  static char buf[4608];
  File f; uint32_t tail = 0, lost = 0, lastFlush = 0; size_t len = 0, attempted = 0, wrote = 0;
  auto flushBuf = [&]() { if (len) { attempted += len; wrote += f.write((const uint8_t*)buf, len); len = 0; } };
  for (;;) {
    int st = sdState.load();
    if (st == SD_OPENING) {
      f = SD.open(sdPath, FILE_WRITE);
      if (!f) { sdState = SD_FAILED; continue; }
      const char* hdr = "host_time,idx,red,ir\n";
      attempted = strlen(hdr); wrote = f.write((const uint8_t*)hdr, attempted);
      tail = 0; len = 0; lost = 0; lastFlush = millis();
      sdState = SD_RUNNING; continue;
    }
    if (st == SD_RUNNING) {
      uint32_t h = ringHead.load(std::memory_order_acquire);
      if (h - tail > RING_SIZE - 64) {                      // fell behind: skip ahead, idx gap will show in the CSV
        uint32_t nt = h - (RING_SIZE - 64); lost += nt - tail; tail = nt;
      }
      int count = 0;
      while (tail != h && count < 512) {
        uint32_t i = tail & (RING_SIZE - 1);
        unsigned long tms = (unsigned long)((uint64_t)tail * 1000ULL / SAMPLE_RATE_HZ);
        len += snprintf(buf + len, sizeof(buf) - len, "%lu.%03lu,%lu,%lu,%lu\n",
                        tms / 1000, tms % 1000, (unsigned long)tail, (unsigned long)ringRed[i], (unsigned long)ringIr[i]);
        tail++; count++;
        if (len >= 4096) flushBuf();
      }
      if (millis() - lastFlush > 2000) { flushBuf(); f.flush(); lastFlush = millis(); }   // bounds loss on power failure
      if (sdStopReq.load() && tail == ringHead.load(std::memory_order_acquire)) {
        flushBuf(); f.flush(); f.close();
        File c = SD.open(sdPath, FILE_READ);
        size_t sz = c ? c.size() : 0; if (c) c.close();
        sdRows = tail; sdLostRows = lost; sdBytesOk = (wrote == attempted) && (sz == attempted);
        sdState = SD_CLOSED; continue;
      }
    }
    vTaskDelay(pdMS_TO_TICKS(10));
  }
}

// ============================ CORE 1: MAX30102 acquisition ============================
inline void pushSample(uint32_t red, uint32_t ir) {
  lastIr = ir;
  if (!recording) return;
  if (REC_SECONDS > 0 && headLocal >= TARGET_SAMPLES) return;
  uint32_t i = headLocal & (RING_SIZE - 1);
  ringRed[i] = red; ringIr[i] = ir;
  headLocal++;
  ringHead.store(headLocal, std::memory_order_release);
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
  sensor.shutDown();
  displayOffDone = false;
  ui(UI_OFF);
  for (int i = 0; i < 50 && !displayOffDone; i++) delay(10);
  SD.end(); sdSPI.end();
  WiFi.mode(WIFI_OFF);
  while (digitalRead(PIN_BTN) == LOW) delay(10);            // wait for release or we wake instantly
  rtc_gpio_pullup_en((gpio_num_t)PIN_BTN);
  rtc_gpio_pulldown_dis((gpio_num_t)PIN_BTN);
  esp_sleep_enable_ext0_wakeup((gpio_num_t)PIN_BTN, 0);
  Serial.println("sleep"); Serial.flush();
  esp_deep_sleep_start();
}

// ============================ upload (SD -> server) ============================
bool wifiConnect() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  uint32_t t = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t < 15000) delay(100);
  return WiFi.status() == WL_CONNECTED;
}

std::vector<String> listCsv() {
  std::vector<String> v;
  File dir = SD.open("/rec");
  if (!dir) return v;
  File e = dir.openNextFile();
  while (e) {
    String n = e.name();
    int s = n.lastIndexOf('/'); if (s >= 0) n = n.substring(s + 1);
    if (n.endsWith(".csv")) v.push_back("/rec/" + n);
    e = dir.openNextFile();
  }
  dir.close();
  return v;
}

int uploadOne(const String& csvPath) {
  String base = csvPath.substring(0, csvPath.length() - 4);
  unsigned long smp = 0, elapsed = 0, lost = 0, sat = 0, low = 0;
  File m = SD.open(base + ".meta", FILE_READ);
  if (m) { String s = m.readString(); m.close(); sscanf(s.c_str(), "%lu %lu %lu %lu %lu", &smp, &elapsed, &lost, &sat, &low); }
  File f = SD.open(csvPath, FILE_READ);
  if (!f) return -1;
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
  int code = http.sendRequest("POST", &f, f.size());
  http.end(); f.close();
  if (code >= 200 && code < 300) {
    if (KEEP_AFTER_UPLOAD) { SD.rename(csvPath, "/sent/" + name); SD.rename(base + ".meta", "/sent/" + name.substring(0, name.length() - 4) + ".meta"); }
    else { SD.remove(csvPath); SD.remove(base + ".meta"); }
  }
  return code;
}

int uploadPending(int* uploaded) {     // returns files still waiting, -1 = no Wi-Fi
  *uploaded = 0;
  auto files = listCsv();
  if (files.empty()) return 0;
  ui(UI_MSG, "Wi-Fi...");
  if (!wifiConnect()) { WiFi.mode(WIFI_OFF); return -1; }
  int left = 0;
  for (auto& p : files) {
    ui(UI_MSG, "Uploading", p.c_str() + 5);
    int code = uploadOne(p);
    Serial.printf("upload %s -> %d\n", p.c_str(), code);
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
  Wire.begin(PIN_SENS_SDA, PIN_SENS_SCL);  Wire.setClock(400000);    // MAX30102 only
  Wire1.begin(PIN_OLED_SDA, PIN_OLED_SCL); Wire1.setClock(400000);   // OLED only
  analogReadResolution(12);
  analogSetPinAttenuation(PIN_VBAT, ADC_11db);
  uiMtx = xSemaphoreCreateMutex();

  if (!display.begin(SSD1306_SWITCHCAPVCC, 0x3C)) { Serial.println("OLED not found"); delay(2000); goSleep(); }
  xTaskCreatePinnedToCore(displayTask, "oled", 6144, nullptr, 2, nullptr, CORE_IO);
  xTaskCreatePinnedToCore(sdTask,      "sd",   8192, nullptr, 3, nullptr, CORE_IO);

  updateBattery();
  if (battPct >= 0 && battMv < LOW_BATT_MV) { ui(UI_MSG, "LOW BATTERY", "Charge me"); delay(3000); goSleep(); }
  ui(UI_MSG, "PPG Recorder", "S3 dual-core"); delay(800);

  sdSPI.begin(PIN_SD_SCK, PIN_SD_MISO, PIN_SD_MOSI, PIN_SD_CS);
  if (!SD.begin(PIN_SD_CS, sdSPI, 20000000) || SD.cardType() == CARD_NONE) {
    ui(UI_MSG, "SD ERROR", "insert/format", "FAT32 card"); delay(4000); goSleep();
  }
  SD.mkdir("/rec"); SD.mkdir("/sent");

  if (!sensor.begin(Wire, I2C_SPEED_FAST)) { ui(UI_MSG, "Sensor ERROR", "check wiring"); delay(3000); goSleep(); }
  sensor.setup(LED_BRIGHTNESS, 1 /*no averaging*/, 2 /*red+IR*/, SAMPLE_RATE_HZ, 411, 16384);
  sensor.clearFIFO();

  while (digitalRead(PIN_BTN) == LOW) delay(10);            // wake press must be released first

  // ---- wait for finger ----
  uint32_t t0 = millis(), okSince = 0, lastUi = 0;
  while (true) {
    pollSensor();
    if (millis() - lastUi > 150) {
      lastUi = millis();
      char l2[24]; snprintf(l2, sizeof(l2), "IR %lu", (unsigned long)lastIr);
      ui(UI_MSG, "Place finger", l2, lastIr >= SAT_IR ? "TOO BRIGHT" : (lastIr < FINGER_MIN_IR ? "no finger" : "hold still"));
    }
    if (lastIr >= FINGER_MIN_IR && lastIr < SAT_IR) { if (!okSince) okSince = millis(); if (millis() - okSince > 2000) break; }
    else okSince = 0;
    if (millis() - t0 > 40000) { ui(UI_MSG, "Timeout"); delay(1500); goSleep(); }
    delay(3);
  }

  // ---- open the CSV on the SD task (core 0) BEFORE sampling starts ----
  Preferences prefs; prefs.begin("ppg", false);              // flash write: done now, never during recording
  uint32_t seq = prefs.getUInt("seq", 0) + 1; prefs.putUInt("seq", seq); prefs.end();
  snprintf(sdPath, sizeof(sdPath), "/rec/r%04lu.csv", (unsigned long)seq);
  ringHead.store(0); headLocal = 0;
  dispResetReq = true;
  sdStopReq = false; sdState = SD_OPENING;
  for (int i = 0; i < 500 && sdState.load() == SD_OPENING; i++) delay(10);
  if (sdState.load() != SD_RUNNING) { ui(UI_MSG, "SD open FAILED"); delay(3000); goSleep(); }

  // ---- record ----
  satCount = lowCount = lostFifo = i2cErrors = 0;
  sensor.clearFIFO();
  ui(UI_REC);
  recording = true;
  int64_t tStart = esp_timer_get_time();
  bool byButton = false;
  while (true) {
    pollSensor();                                           // everything on core 1 is just this loop
    if (REC_SECONDS > 0 && headLocal >= TARGET_SAMPLES) break;
    if (stopPressed()) { byButton = true; break; }
    if (sdState.load() == SD_FAILED) break;
    delay(2);
  }
  recording = false;
  uint32_t elapsedMs = (uint32_t)((esp_timer_get_time() - tStart) / 1000);
  sensor.shutDown();

  // ---- close file on core 0 ----
  ui(UI_MSG, "Saving...");
  sdStopReq = true;
  for (int i = 0; i < 1500 && sdState.load() != SD_CLOSED && sdState.load() != SD_FAILED; i++) delay(10);
  bool saved = (sdState.load() == SD_CLOSED) && sdBytesOk;
  uint32_t totalLost = lostFifo + i2cErrors + sdLostRows;
  Serial.printf("samples=%lu elapsed=%lums fifoLost=%lu i2cErr=%lu sdLost=%lu sat=%lu low=%lu saved=%d byButton=%d\n",
                (unsigned long)headLocal, (unsigned long)elapsedMs, (unsigned long)lostFifo, (unsigned long)i2cErrors,
                (unsigned long)sdLostRows, (unsigned long)satCount, (unsigned long)lowCount, saved, byButton);
  if (!saved) { ui(UI_MSG, "SAVE FAILED", "check SD card"); delay(5000); goSleep(); }

  String metaPath = String(sdPath).substring(0, strlen(sdPath) - 4) + ".meta";
  File m = SD.open(metaPath, FILE_WRITE);
  if (m) { m.printf("%lu %lu %lu %lu %lu", (unsigned long)headLocal, (unsigned long)elapsedMs, (unsigned long)totalLost,
                    (unsigned long)satCount, (unsigned long)lowCount); m.close(); }

  // ---- upload ----
  int up = 0, left = -2;
  if (UPLOAD_ENABLED) left = uploadPending(&up);
  updateBattery();

  char l2[24], l3[24], l4[24];
  snprintf(l2, sizeof(l2), "%lu smp lost %lu", (unsigned long)headLocal, (unsigned long)totalLost);
  snprintf(l3, sizeof(l3), "sat %lu lowIR %lu", (unsigned long)satCount, (unsigned long)lowCount);
  if (left == -2)      snprintf(l4, sizeof(l4), "SD %s", sdPath + 5);
  else if (left == -1) snprintf(l4, sizeof(l4), "No WiFi, on SD");
  else if (left == 0)  snprintf(l4, sizeof(l4), "Uploaded OK (%d)", up);
  else                 snprintf(l4, sizeof(l4), "Upload fail, on SD");
  ui(UI_MSG, "DONE", l2, l3, l4);
  delay(7000);
  goSleep();
}

void loop() {}
