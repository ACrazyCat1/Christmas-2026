#include <WiFi.h>
#include <WiFiUdp.h>
#include <FastLED.h>
#include <WiFiManager.h>
#include <Preferences.h>

// ---------- config ----------
#define DATA_PIN    D1
#define SETUP_PIN   D0          // short to GND at boot to force WiFi setup
#define NUM_LEDS    100
#define COLOR_ORDER RGB

const char*    AP_NAME      = "LED-Strip-Setup";
const uint16_t PORT         = 4210;
const size_t   FRAME_BYTES  = NUM_LEDS * 3;

const uint32_t CONNECT_TIMEOUT_MS = 15000;
const uint32_t FAIL_DISPLAY_MS    = 5000;
const uint32_t PORTAL_TIMEOUT_MS  = 180000;
const uint32_t STREAM_TIMEOUT_MS  = 500;

// ---------- state ----------
WiFiUDP     udp;
Preferences prefs;
CRGB        leds[NUM_LEDS];

unsigned long lastFrame = 0;
bool idle = true;

// ---------- status animations ----------
void showConnecting() {
    uint8_t v = beatsin8(20, 10, 200);
    fill_solid(leds, NUM_LEDS, CHSV(HUE_BLUE, 255, v));
    FastLED.show();
}

void showFailed() {
    uint16_t t = millis() % 800;
    bool on = (t < 100) || (t >= 200 && t < 300);
    fill_solid(leds, NUM_LEDS, on ? CRGB(255, 0, 0) : CRGB::Black);
    FastLED.show();
}

void showPortal() {
    uint8_t v = beatsin8(30, 10, 200);
    fill_solid(leds, NUM_LEDS, CHSV(HUE_PURPLE, 255, v));
    FastLED.show();
}

void showAddress() {
    IPAddress ip = WiFi.localIP();
    int ledIndex = 0;

    // Loop through the four IP octets
    for (int octet = 0; octet < 4; octet++) {

        // Display each octet as 8 bits
        for (int bit = 7; bit >= 0; bit--) {

            bool value = (ip[octet] >> bit) & 1;

            leds[ledIndex] = value ? CRGB::White : CRGB::Black;

            ledIndex++;
        }
        leds[ledIndex] = CHSV(HUE_RED, 255, 255);
        ledIndex++;
    }

    FastLED.show();
}

// ---------- saved credentials (own storage, independent of WiFi driver) ----------
bool loadCreds(String &ssid, String &pass) {
    prefs.begin("wifi", true);
    ssid = prefs.getString("ssid", "");
    pass = prefs.getString("pass", "");
    prefs.end();
    return ssid.length() > 0;
}

void saveCreds() {
    String newSsid = WiFi.SSID();
    String newPass = WiFi.psk();
    if (newSsid.length() == 0) return;

    String oldSsid, oldPass;
    loadCreds(oldSsid, oldPass);
    if (oldSsid == newSsid && oldPass == newPass) return;   // avoid needless flash writes

    prefs.begin("wifi", false);
    prefs.putString("ssid", newSsid);
    prefs.putString("pass", newPass);
    prefs.end();
    Serial.print("Saved credentials for: ");
    Serial.println(newSsid);
}

bool hasSavedNetwork() {
    String ssid, pass;
    return loadCreds(ssid, pass);
}

// ---------- WiFi ----------
bool connectSaved() {
    String ssid, pass;
    if (!loadCreds(ssid, pass)) return false;

    Serial.print("Connecting to saved network: ");
    Serial.println(ssid);

    WiFi.disconnect();
    WiFi.begin(ssid.c_str(), pass.c_str());

    unsigned long start = millis();
    while (WiFi.status() != WL_CONNECTED &&
        millis() - start < CONNECT_TIMEOUT_MS) {
        showConnecting();
    delay(10);
        }

        return WiFi.status() == WL_CONNECTED;
}

bool runPortal() {
    WiFiManager wm;

    wm.setConfigPortalBlocking(false);
    wm.startConfigPortal(AP_NAME);

    unsigned long start = millis();

    while (WiFi.status() != WL_CONNECTED &&
        millis() - start < PORTAL_TIMEOUT_MS) {
        wm.process();
    showPortal();
    delay(10);
        }

        if (WiFi.status() != WL_CONNECTED) {
            wm.stopConfigPortal();
            WiFi.mode(WIFI_STA);
            return false;
        }

        WiFi.mode(WIFI_STA);   // drop the setup AP now that we're connected
        saveCreds();
        return true;
}

// ---------- connection handling ----------
void connectOrSetup(bool forcePortal) {

    // Setup pin held LOW at boot: force WiFi setup portal
    if (forcePortal) {
        Serial.println("Setup mode requested.");
        WiFi.disconnect();
        if (runPortal()) return;
    }

    // Normal WiFi connection
    while (WiFi.status() != WL_CONNECTED) {

        if (connectSaved()) break;

        if (hasSavedNetwork()) {
            unsigned long start = millis();
            while (millis() - start < FAIL_DISPLAY_MS) {
                showFailed();
                delay(10);
            }
        }

        Serial.println("Starting WiFi setup portal...");

        if (runPortal()) break;
    }
}

// ---------- setup ----------
void setup() {
    Serial.begin(115200);

    // Read setup trigger before starting WiFi (short D0 to GND for setup)
    pinMode(SETUP_PIN, INPUT_PULLUP);
    delay(10);
    bool forcePortal = (digitalRead(SETUP_PIN) == LOW);

    Serial.println();
    Serial.println("Starting LED controller...");
    Serial.println(forcePortal ? "D0 LOW: Setup mode requested."
    : "D0 HIGH: Normal startup.");

    FastLED.addLeds<WS2811, DATA_PIN, COLOR_ORDER>(leds, NUM_LEDS);
    FastLED.setBrightness(255);

    WiFi.persistent(false);    // we store credentials ourselves
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);      // no modem sleep: steadier UDP latency

    String savedSsid, savedPass;
    Serial.print("Saved SSID: ");
    Serial.println(loadCreds(savedSsid, savedPass) ? savedSsid : String("(none)"));

    connectOrSetup(forcePortal);

    Serial.print("Connected. IP address: ");
    Serial.println(WiFi.localIP());

    showAddress();
    // FastLED.clear(true);
    udp.begin(PORT);
}

// ---------- main loop ----------
void loop() {
    bool gotFrame = false;
    int size;

    // Drain queued packets, keeping only the newest frame
    while ((size = udp.parsePacket()) > 0) {
        if ((size_t)size == FRAME_BYTES) {
            udp.read((uint8_t*)leds, size);
            gotFrame = true;
        } else {
            udp.flush();
        }
    }

    if (gotFrame) {
        lastFrame = millis();
        idle = false;
        FastLED.show();

    } else if (!idle && millis() - lastFrame > STREAM_TIMEOUT_MS) {
        showAddress();
        // FastLED.clear(true);
        idle = true;
    }
}
