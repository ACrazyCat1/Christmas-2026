#include <ESP8266WiFi.h>
#include <WiFiUdp.h>
#include <FastLED.h>
#include <WiFiManager.h>       // tzapu/WiFiManager
 
// ---------- config ----------
#define DATA_PIN    5          // D1
#define NUM_LEDS    100
#define COLOR_ORDER RGB
 
const char*    AP_NAME            = "LED-Strip-Setup";
const uint16_t PORT               = 4210;
const size_t   FRAME_BYTES        = NUM_LEDS * 3;   // raw RGB frame
 
const uint32_t CONNECT_TIMEOUT_MS = 15000;
const uint32_t FAIL_DISPLAY_MS    = 5000;
const uint32_t PORTAL_TIMEOUT_MS  = 180000;
const uint32_t STREAM_TIMEOUT_MS  = 500;            // no frames for this long = stream lost
 
const uint32_t DRD_MAGIC          = 0xD0B1E555;     // any unlikely value
const uint32_t DRD_WINDOW_MS      = 2000;           // second press must come within this
 
// ---------- state ----------
WiFiUDP udp;
CRGB leds[NUM_LEDS];
unsigned long lastFrame = 0;
bool idle = true;
 
// ---------- status animations ----------
void showConnecting() {            // slow blue pulse
  uint8_t v = beatsin8(20, 10, 200);
  fill_solid(leds, NUM_LEDS, CHSV(HUE_BLUE, 255, v));
  FastLED.show();
}
 
void showFailed() {                // fast red double blink
  uint16_t t = millis() % 800;
  bool on = (t < 100) || (t >= 200 && t < 300);
  fill_solid(leds, NUM_LEDS, on ? CRGB(255, 0, 0) : CRGB::Black);
  FastLED.show();
}
 
void showPortal() {                // purple pulse = setup mode
  uint8_t v = beatsin8(30, 10, 200);
  fill_solid(leds, NUM_LEDS, CHSV(HUE_PURPLE, 255, v));
  FastLED.show();
}
 
// ---------- WiFi ----------
bool hasSavedNetwork() {
  return WiFi.SSID().length() > 0;
}
 
bool connectSaved() {
  if (!hasSavedNetwork()) return false;
  WiFi.begin();                           // credentials from flash
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < CONNECT_TIMEOUT_MS) {
    showConnecting();
    delay(10);
  }
  return WiFi.status() == WL_CONNECTED;
}
 
bool runPortal() {
  WiFiManager wm;
  wm.setConfigPortalBlocking(false);
  wm.startConfigPortal(AP_NAME);          // add a 2nd arg for an AP password
 
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < PORTAL_TIMEOUT_MS) {
    wm.process();
    showPortal();
    delay(10);
  }
  if (WiFi.status() != WL_CONNECTED) wm.stopConfigPortal();
  return WiFi.status() == WL_CONNECTED;
}
 
// Connects to the saved network, falling back to the setup portal.
// forcePortal = open the portal first (used by the double-reset).
void connectOrSetup(bool forcePortal) {
  if (forcePortal && runPortal()) return;
 
  while (WiFi.status() != WL_CONNECTED) {
    if (connectSaved()) break;
 
    if (hasSavedNetwork()) {
      unsigned long start = millis();
      while (millis() - start < FAIL_DISPLAY_MS) { showFailed(); delay(10); }
    }
    if (runPortal()) break;
  }
}
 
// ---------- double-reset detection ----------
bool checkDoubleReset() {
  uint32_t v = 0;
  ESP.rtcUserMemoryRead(0, &v, sizeof(v));
 
  bool buttonReset = ESP.getResetInfoPtr()->reason == REASON_EXT_SYS_RST;
  bool isDouble = false;
 
  if (buttonReset && v == DRD_MAGIC) {
    isDouble = true;                         // flag was still set: second press
  } else if (buttonReset) {
    v = DRD_MAGIC;                           // first press: set flag, wait for a second
    ESP.rtcUserMemoryWrite(0, &v, sizeof(v));
    fill_solid(leds, NUM_LEDS, CRGB(40, 40, 40));   // dim white = "press again now"
    FastLED.show();
    delay(DRD_WINDOW_MS);
    FastLED.clear(true);
  }
 
  v = 0;                                     // clear the flag either way
  ESP.rtcUserMemoryWrite(0, &v, sizeof(v));
  return isDouble;
}
 
// ---------- main ----------
void setup() {
  Serial.begin(115200);
 
  FastLED.addLeds<WS2811, DATA_PIN, COLOR_ORDER>(leds, NUM_LEDS);
  FastLED.setBrightness(255);
 
  WiFi.mode(WIFI_STA);
  connectOrSetup(checkDoubleReset());
 
  Serial.print("Connected. IP address: ");
  Serial.println(WiFi.localIP());
 
  FastLED.clear(true);
  udp.begin(PORT);
}
 
void loop() {
  bool gotFrame = false;
  int size;
 
  // drain everything queued, keep only the newest frame
  while ((size = udp.parsePacket()) > 0) {
    if (size == FRAME_BYTES) {
      udp.read((uint8_t*)leds, size);              // CRGB is 3 bytes: r,g,b
      gotFrame = true;
    } else {
      udp.flush();                                 // wrong size, ignore
    }
  }
 
  if (gotFrame) {
    lastFrame = millis();
    idle = false;
    FastLED.show();
  } else if (!idle && millis() - lastFrame > STREAM_TIMEOUT_MS) {
    FastLED.clear(true);                           // stream lost: blank the strip once
    idle = true;
  }
}
 