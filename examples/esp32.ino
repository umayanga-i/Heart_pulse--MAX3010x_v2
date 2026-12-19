// Upload /subject05.csv from an SPI SD card once per boot.
// Classic ESP32 wiring: CS=5, SCK=18, MISO=19, MOSI=23, shared GND.
// Use a 3.3 V-compatible SD module. Change the pins for your board/wiring.
// Copy subject05.csv to the root of a FAT32 SD card before powering on.
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <time.h>
#include <SPI.h>
#include <SD.h>

const char* WIFI_SSID = "1";
const char* WIFI_PASSWORD = "47426077";
const char* API_KEY = "ewr3r4ersd3ry4ger34re";
// Replace YOUR_COMPUTER_LAN_IP with the server computer's WiFi/LAN address.
// Start the local server with --host 0.0.0.0 so the ESP32 can reach a it.
// Alternatively use your deployed https://.../api/esp/upload endpoint.
const char* UPLOAD_URL = "http://192.168.8.101:8000/api/esp/upload";
const char* CSV_PATH = "/subject05.csv";
const char* CSV_FILENAME = "subject05.csv";
constexpr int SD_CS = 5;
constexpr int SD_SCK = 18;
constexpr int SD_MISO = 19;
constexpr int SD_MOSI = 23;
constexpr size_t MAX_CSV_BYTES = 10UL * 1024UL * 1024UL;

static const char ISRG_CA_BUNDLE[] PROGMEM = R"PEM(
-----BEGIN CERTIFICATE-----
MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAwhttps://pleth.umayanga.dev
TzELMAkGA1UEBhMCVVMxKTAnBgNVBAoTIEludGVybmV0IFNlY3VyaXR5IFJlc2Vh
cmNoIEdyb3VwMRUwEwYDVQQDEwxJU1JHIFJvb3QgWDEwHhcNMTUwNjA0MTEwNDM4
WhcNMzUwNjA0MTEwNDM4WjBPMQswCQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJu
ZXQgU2VjdXJpdHkgUmVzZWFyY2ggR3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBY
MTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAK3oJHP0FDfzm54rVygc
h77ct984kIxuPOZXoHj3dcKi/vVqbvYATyjb3miGbESTtrFj/RQSa78f0uoxmyF+
0TM8ukj13Xnfs7j/EvEhmkvBioZxaUpmZmyPfjxwv60pIgbz5MDmgK7iS4+3mX6U
A5/TR5d8mUgjU+g4rk8Kb4Mu0UlXjIB0ttov0DiNewNwIRt18jA8+o+u3dpjq+sW
T8KOEUt+zwvo/7V3LvSye0rgTBIlDHCNAymg4VMk7BPZ7hm/ELNKjD+Jo2FR3qyH
B5T0Y3HsLuJvW5iB4YlcNHlsdu87kGJ55tukmi8mxdAQ4Q7e2RCOFvu396j3x+UC
B5iPNgiV5+I3lg02dZ77DnKxHZu8A/lJBdiB3QW0KtZB6awBdpUKD9jf1b0SHzUv
KBds0pjBqAlkd25HN7rOrFleaJ1/ctaJxQZBKT5ZPt0m9STJEadao0xAH0ahmbWn
OlFuhjuefXKnEgV4We0+UXgVCwOPjdAvBbI+e0ocS3MFEvzG6uBQE3xDk3SzynTn
jh8BCNAw1FtxNrQHusEwMFxIt4I7mKZ9YIqioymCzLq9gwQbooMDQaHWBfEbwrbw
qHyGO0aoSCqI3Haadr8faqU9GY/rOPNk3sgrDQoo//fb4hVC1CLQJ13hef4Y53CI
rU7m2Ys6xt0nUW7/vGT1M0NPAgMBAAGjQjBAMA4GA1UdDwEB/wQEAwIBBjAPBgNV
HRMBAf8EBTADAQH/MB0GA1UdDgQWBBR5tFnme7bl5AFzgAiIyBpY9umbbjANBgkq
hkiG9w0BAQsFAAOCAgEAVR9YqbyyqFDQDLHYGmkgJykIrGF1XIpu+ILlaS/V9lZL
ubhzEFnTIZd+50xx+7LSYK05qAvqFyFWhfFQDlnrzuBZ6brJFe+GnY+EgPbk6ZGQ
3BebYhtF8GaV0nxvwuo77x/Py9auJ/GpsMiu/X1+mvoiBOv/2X/qkSsisRcOj/KK
NFtY2PwByVS5uCbMiogziUwthDyC3+6WVwW6LLv3xLfHTjuCvjHIInNzktHCgKQ5
ORAzI4JMPJ+GslWYHb4phowim57iaztXOoJwTdwJx4nLCgdNbOhdjsnvzqvHu7Ur
TkXWStAmzOVyyghqpZXjFaH3pO3JLF+l+/+sKAIuvtd7u+Nxe5AW0wdeRlN8NwdC
jNPElpzVmbUq4JUagEiuTDkHzsxHpFKVK7q4+63SM1N95R1NbdWhscdCb+ZAJzVc
oyi3B43njTOQ5yOf+1CceWxG1bQVs5ZufpsMljq4Ui0/1lvh+wjChP4kqKOJ2qxq
4RgqsahDYVvTH9w7jXbyLeiNdd8XM2w9U/t7y0Ff/9yi0GE44Za4rF2LN9d11TPA
mRGunUHBcnWEvgJBQl9nJEiU0Zsnvgc/ubhPgXRR4Xq37Z0j4r7g1SgEEzwxA57d
emyPxgcYxn/eR44/KJ4EBs+lVDR3veyJm+kXQ99b21/+jh5Xos1AnX5iItreGCc=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIICGzCCAaGgAwIBAgIQQdKd0XLq7qeAwSxs6S+HUjAKBggqhkjOPQQDAzBPMQsw
CQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJuZXQgU2VjdXJpdHkgUmVzZWFyY2gg
R3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBYMjAeFw0yMDA5MDQwMDAwMDBaFw00
MDA5MTcxNjAwMDBaME8xCzAJBgNVBAYTAlVTMSkwJwYDVQQKEyBJbnRlcm5ldCBT
ZWN1cml0eSBSZXNlYXJjaCBHcm91cDEVMBMGA1UEAxMMSVNSRyBSb290IFgyMHYw
EAYHKoZIzj0CAQYFK4EEACIDYgAEzZvVn4CDCuwJSvMWSj5cz3es3mcFDR0HttwW
+1qLFNvicWDEukWVEYmO6gbf9yoWHKS5xcUy4APgHoIYOIvXRdgKam7mAHf7AlF9
ItgKbppbd9/w+kHsOdx1ymgHDB/qo0IwQDAOBgNVHQ8BAf8EBAMCAQYwDwYDVR0T
AQH/BAUwAwEB/zAdBgNVHQ4EFgQUfEKWrt5LSDv6kviejM9ti6lyN5UwCgYIKoZI
zj0EAwMDaAAwZQIwe3lORlCEwkSHRhtFcP9Ymd70/aTSVaYgLXTWNLxBo1BfASdW
tL4ndQavEi51mI38AjEAi/V3bNTIZargCyzuFJ0nN6T5U6VR5CmD1/iQMVtCnwr1
/q4AaOeMSQ+2b1tbFfLn
-----END CERTIFICATE-----
)PEM";

// Stream the file directly from SD; do not load the whole CSV into RAM.
bool uploadCsv(Stream& csv, size_t bytes) {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("WiFi not connected; file retained.");
    return false;
  }
  const bool secure = String(UPLOAD_URL).startsWith("https://");
  if (secure && time(nullptr) < 1700000000) {
    Serial.println("Clock not synchronized for HTTPS; file retained.");
    return false;
  }
  WiFiClient plain;
  WiFiClientSecure tls;
  HTTPClient http;
  http.setConnectTimeout(15000);
  http.setTimeout(60000); // HTTPClient timeout is uint16_t (maximum 65535 ms).
  bool opened;
  if (secure) {
    tls.setCACert(ISRG_CA_BUNDLE);
    tls.setHandshakeTimeout(30);
    opened = http.begin(tls, UPLOAD_URL);
  } else if (String(UPLOAD_URL).startsWith("http://")) {
    opened = http.begin(plain, UPLOAD_URL);
  } else {
    Serial.println("UPLOAD_URL must start with http:// or https://.");
    return false;
  }
  if (!opened) {
    Serial.println("Could not initialize upload connection.");
    return false;
  }
  http.addHeader("Content-Type", "text/csv");
  http.addHeader("X-API-Key", API_KEY);
  http.addHeader("X-Device-Id", "esp32-sd");
  http.addHeader("X-Filename", CSV_FILENAME);
  http.addHeader("X-Subject-Name", "Subject 05");
  // Age and gender are left unspecified; edit subject details in the website.
  int code = http.sendRequest("POST", &csv, bytes);
  Serial.printf("Upload HTTP status: %d\n", code);
  if (code < 0) Serial.println(HTTPClient::errorToString(code));
  bool success = code == 201;
  if (success) {
    Serial.println("subject05.csv saved on server. Original SD file retained.");
  } else {
    Serial.println("Upload not confirmed. File retained; check website before retrying.");
    if (code == 401) Serial.println("Check API_KEY matches the server ESP_API_KEY.");
    if (code == 400 || code == 413) Serial.println("Check CSV format and size (maximum 10 MiB).");
  }
  http.end();
  return success;
}

void setup() {
  Serial.begin(115200);
  delay(500);
  SPI.begin(SD_SCK, SD_MISO, SD_MOSI, SD_CS);
  if (!SD.begin(SD_CS, SPI, 4000000) || SD.cardType() == CARD_NONE) {
    Serial.println("SD mount failed. Check card, power and SPI wiring.");
    return;
  }
  File csv = SD.open(CSV_PATH, FILE_READ);
  if (!csv || csv.isDirectory()) {
    Serial.println("Cannot open /subject05.csv. Put it in the SD card root.");
    csv.close();
    return;
  }
  const size_t bytes = csv.size();
  Serial.printf("Found subject05.csv: %lu bytes\n", static_cast<unsigned long>(bytes));
  if (bytes == 0 || bytes > MAX_CSV_BYTES) {
    Serial.println("CSV must contain data and be no larger than 10 MiB.");
    csv.close();
    return;
  }
  if (String(UPLOAD_URL).indexOf("YOUR_COMPUTER_LAN_IP") >= 0 ||
      String(UPLOAD_URL).indexOf("127.0.0.1") >= 0 ||
      String(UPLOAD_URL).indexOf("localhost") >= 0) {
    Serial.println("Set UPLOAD_URL to your computer's LAN IP or deployed HTTPS domain.");
    csv.close();
    return;
  }
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.println("Connecting to WiFi...");
  unsigned long began = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - began < 30000) delay(250);
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("WiFi connection timed out. Check WiFi settings.");
    csv.close();
    return;
  }
  if (String(UPLOAD_URL).startsWith("https://")) {
    Serial.println("Synchronizing clock for HTTPS...");
    configTime(0, 0, "pool.ntp.org", "time.cloudflare.com");
    began = millis();
    while (time(nullptr) < 1700000000 && millis() - began < 30000) delay(250);
  }
  Serial.println("Uploading subject05.csv...");
  uploadCsv(csv, bytes);
  csv.close();
}

void loop() {
  // One attempt per boot. Check the website before resetting to retry:
  // a lost response may still mean the server saved the upload.
  delay(1000);
}
