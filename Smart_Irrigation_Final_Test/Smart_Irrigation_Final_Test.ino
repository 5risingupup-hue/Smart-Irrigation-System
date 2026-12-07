/*
  Smart Irrigation System - Integrated Final Test
  Board: Arduino UNO R3
  OLED: SSD1306 128x64, I2C 0x3C
  SHT3x: I2C 0x44
  Soil probe: HW-103 AO -> A0
  Active-high buzzer: D8
  Relay IN: D9

  SAFETY: Pump is DISABLED by default.
  Disconnect the HW-131 pump power before first upload and relay tests.
  Verify relay active level and calibrate soil readings before enabling pump.
*/

#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <Adafruit_SHT31.h>

const byte SOIL_PIN   = A0;
const byte BUZZER_PIN = 8;
const byte RELAY_PIN  = 9;

const byte OLED_ADDR = 0x3C;
const byte SHT_ADDR  = 0x44;
const int SCREEN_WIDTH = 128;
const int SCREEN_HEIGHT = 64;

// 1. First run: keep both settings false.
const bool SOIL_CALIBRATED = false;
const bool ENABLE_AUTO_PUMP = false;

// 2. After reading raw values, replace with YOUR measured values.
//    These are example values, not measurements of your sensor.
const int SOIL_DRY_RAW = 800;  // probe in dry air / dry soil
const int SOIL_WET_RAW = 350;  // probe inserted in wet soil

// 3. Only after confirming relay behavior with pump power disconnected:
//    Most modules are active LOW; some are active HIGH.
const bool RELAY_ACTIVE_LOW = true;

const int DRY_BELOW_PERCENT = 30;
const unsigned long PUMP_MAX_ON_MS = 3000UL;    // up to 3 seconds per cycle
const unsigned long PUMP_COOLDOWN_MS = 60000UL; // 60-second minimum interval
const unsigned long SAMPLE_MS = 1000UL;

Adafruit_SSD1306 display(SCREEN_WIDTH, SCREEN_HEIGHT, &Wire, -1);
Adafruit_SHT31 sht31 = Adafruit_SHT31();

bool oledOK = false;
bool shtOK = false;
bool pumpOn = false;
bool pumpHasRun = false;
unsigned long pumpStartAt = 0;
unsigned long lastPumpStopAt = 0;
unsigned long lastSampleAt = 0;

float temperatureC = NAN;
float humidityPct = NAN;
int soilRaw = 0;
int soilPct = -1;
bool soilDry = false;

void setRelay(bool on) {
  digitalWrite(RELAY_PIN, on == RELAY_ACTIVE_LOW ? LOW : HIGH);
}

int readSoilAverage() {
  long sum = 0;
  for (int i = 0; i < 10; i++) {
    sum += analogRead(SOIL_PIN);
    delay(3);
  }
  return (int)(sum / 10);
}

void drawScreen() {
  if (!oledOK) return;

  display.clearDisplay();
  display.setTextColor(SSD1306_WHITE);
  display.setTextSize(1);

  display.setCursor(0, 0);
  display.print(F("T:"));
  if (shtOK && !isnan(temperatureC)) display.print(temperatureC, 1);
  else display.print(F("--"));
  display.print(F("C  H:"));
  if (shtOK && !isnan(humidityPct)) display.print(humidityPct, 1);
  else display.print(F("--"));
  display.print(F("%"));

  display.setCursor(0, 12);
  display.print(F("Soil ADC: "));
  display.print(soilRaw);

  display.setCursor(0, 24);
  if (SOIL_CALIBRATED && SOIL_DRY_RAW != SOIL_WET_RAW) {
    display.print(F("Soil: "));
    display.print(soilPct);
    display.print(F("%"));
  } else {
    display.print(F("Soil: UNCALIBRATED"));
  }

  display.setCursor(0, 36);
  display.print(F("State: "));
  if (!SOIL_CALIBRATED) display.print(F("TEST"));
  else display.print(soilDry ? F("DRY") : F("OK"));

  display.setCursor(0, 48);
  display.print(F("Pump: "));
  display.print(pumpOn ? F("ON") : F("OFF"));
  if (!ENABLE_AUTO_PUMP) display.print(F(" (LOCKED)"));

  display.display();
}

void logSerial() {
  Serial.print(F("Temperature: "));
  if (shtOK && !isnan(temperatureC)) Serial.print(temperatureC, 1);
  else Serial.print(F("N/A"));
  Serial.print(F(" C | Humidity: "));
  if (shtOK && !isnan(humidityPct)) Serial.print(humidityPct, 1);
  else Serial.print(F("N/A"));
  Serial.print(F(" % | Soil ADC: "));
  Serial.print(soilRaw);

  if (SOIL_CALIBRATED && SOIL_DRY_RAW != SOIL_WET_RAW) {
    Serial.print(F(" | Soil: "));
    Serial.print(soilPct);
    Serial.print(F(" % | State: "));
    Serial.print(soilDry ? F("DRY") : F("OK"));
  } else {
    Serial.print(F(" | NOT CALIBRATED"));
  }

  Serial.print(F(" | Pump: "));
  Serial.println(pumpOn ? F("ON") : F("OFF"));
}

void stopPump(unsigned long now) {
  setRelay(false);
  pumpOn = false;
  pumpHasRun = true;
  lastPumpStopAt = now;
  Serial.println(F("Pump STOP (max duration or soil not dry)."));
}

void updatePump(unsigned long now) {
  if (!ENABLE_AUTO_PUMP || !SOIL_CALIBRATED || SOIL_DRY_RAW == SOIL_WET_RAW) {
    if (pumpOn) stopPump(now);
    return;
  }

  if (pumpOn) {
    if (now - pumpStartAt >= PUMP_MAX_ON_MS || !soilDry) {
      stopPump(now);
    }
    return;
  }

  if (soilDry && (!pumpHasRun || now - lastPumpStopAt >= PUMP_COOLDOWN_MS)) {
    pumpOn = true;
    pumpStartAt = now;
    setRelay(true);
    Serial.println(F("Pump START (max 3 seconds)."));
  }
}

void setup() {
  pinMode(BUZZER_PIN, OUTPUT);
  digitalWrite(BUZZER_PIN, LOW);
  // Brief startup beep to verify the active-high buzzer.
  digitalWrite(BUZZER_PIN, HIGH);
  delay(120);
  digitalWrite(BUZZER_PIN, LOW);

  // Preload OFF output state before switching the pin to OUTPUT.
  // This requires RELAY_ACTIVE_LOW to match the physical module.
  setRelay(false);
  pinMode(RELAY_PIN, OUTPUT);

  Serial.begin(9600);
  Wire.begin();
  oledOK = display.begin(SSD1306_SWITCHCAPVCC, OLED_ADDR);
  shtOK = sht31.begin(SHT_ADDR);

  Serial.println(F("=== SMART IRRIGATION FINAL TEST ==="));
  Serial.println(F("OLED: 0x3C | SHT31: 0x44 | Soil: A0 | Buzzer: D8 | Relay: D9"));
  Serial.println(oledOK ? F("OLED: OK") : F("OLED: NOT FOUND"));
  Serial.println(shtOK ? F("SHT31: OK") : F("SHT31: NOT FOUND"));
  Serial.println(ENABLE_AUTO_PUMP ? F("WARNING: AUTO PUMP ENABLED") : F("SAFETY: AUTO PUMP DISABLED"));
  if (!SOIL_CALIBRATED) Serial.println(F("Read dry/wet Soil ADC first, then calibrate."));

  if (oledOK) {
    display.clearDisplay();
    display.setTextSize(1);
    display.setTextColor(SSD1306_WHITE);
    display.setCursor(0, 0);
    display.println(F("Smart Irrigation"));
    display.println(F("Starting test..."));
    display.display();
  }

  lastSampleAt = millis() - SAMPLE_MS;
}

void loop() {
  unsigned long now = millis();

  if (now - lastSampleAt >= SAMPLE_MS) {
    lastSampleAt = now;

    if (shtOK) {
      temperatureC = sht31.readTemperature();
      humidityPct = sht31.readHumidity();
    }

    soilRaw = readSoilAverage();
    if (SOIL_CALIBRATED && SOIL_DRY_RAW != SOIL_WET_RAW) {
      soilPct = (int)map(soilRaw, SOIL_WET_RAW, SOIL_DRY_RAW, 100, 0);
      soilPct = constrain(soilPct, 0, 100);
      soilDry = soilPct < DRY_BELOW_PERCENT;
    } else {
      soilPct = -1;
      soilDry = false;
    }

    logSerial();
    drawScreen();
  }

  now = millis();
  updatePump(now);

  // Short beep every ~5 seconds if calibrated soil is dry.
  // Buzzer is suppressed while the pump is running.
  bool beep = SOIL_CALIBRATED && soilDry && !pumpOn && (now % 5000UL < 120UL);
  digitalWrite(BUZZER_PIN, beep ? HIGH : LOW);
}
