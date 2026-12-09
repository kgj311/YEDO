#include <Arduino.h>
#include <Wire.h>
#if defined(ARDUINO_TUYA_T5AI_CORE)
#include "t5_motion_ble.h"
#include <tkl_wifi.h>
constexpr unsigned imuSda = 21, imuScl = 22;
#else
#include <WiFi.h>
#include <WiFiUdp.h>
constexpr unsigned imuSda = SDA, imuScl = SCL;
#if __has_include("wifi_config.h")
#include "wifi_config.h"
#else
#include "wifi_config.example.h"
#endif

constexpr uint16_t PC_PORT = 4210;
WiFiUDP udp;
uint32_t lastConnect = 0;
bool connected = false;
#endif
constexpr uint32_t SAMPLE_MS = 20;
String deviceId;
uint8_t imuAddress = 0;
uint32_t sequence = 0;
uint32_t lastSample = 0;
uint32_t lastProbe = 0;

bool writeRegister(uint8_t address, uint8_t reg, uint8_t value) {
  Wire.beginTransmission(address);
  Wire.write(reg);
  Wire.write(value);
  return Wire.endTransmission() == 0;
}

bool readRegisters(uint8_t address, uint8_t reg, uint8_t *data, size_t count) {
  Wire.beginTransmission(address);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0 || Wire.requestFrom(address, count) != count) {
    return false;
  }
  for (size_t i = 0; i < count; ++i) data[i] = Wire.read();
  return true;
}

uint8_t findImu() {
  for (uint8_t address = 0x68; address <= 0x69; ++address) {
    uint8_t identity;
    if (!readRegisters(address, 0x75, &identity, 1)) continue;
    char msg[48];
    snprintf(msg, sizeof(msg), "I2C 0x%02X WHO_AM_I=0x%02X", address, identity);
    Serial.println(msg);
    // MPU-6050 and MPU-6500 share the six measurement registers and scale factors.
    if ((identity != 0x68 && identity != 0x70) || !writeRegister(address, 0x6B, 0x01)) continue;
    delay(100);  // Wake and settle before configuring the sample clock.
    if (writeRegister(address, 0x1A, 4) &&      // DLPF about 20 Hz
        writeRegister(address, 0x19, 19) &&     // 1 kHz / 20 = 50 Hz
        writeRegister(address, 0x1B, 0x10) &&   // gyro +/-1000 deg/s
        writeRegister(address, 0x1C, 0x10) &&   // accelerometer +/-8 g
        (identity != 0x70 || writeRegister(address, 0x1D, 4))) { // MPU-6500 accel DLPF
      Serial.println(identity == 0x70 ? "Ready MPU-6500" : "Ready MPU-6050");
      return address;
    }
  }
  char msg[80];
  snprintf(msg, sizeof(msg), "No ready MPU6050. Check 3V3/GND, SDA=%u, SCL=%u.", imuSda, imuScl);
  Serial.println(msg);
  return 0;
}

#if !defined(ARDUINO_TUYA_T5AI_CORE)
void updateWifi(uint32_t now) {
  if (!WIFI_SSID[0]) return;
  bool online = WiFi.status() == WL_CONNECTED;
  if (online && !connected) {
    Serial.printf("Wi-Fi up: %s -> %s:%u\n", WiFi.localIP().toString().c_str(),
                  PC_IP.toString().c_str(), PC_PORT);
  } else if (!online && connected) {
    udp.stop();
    Serial.println("Wi-Fi disconnected");
  }
  connected = online;
  if (!online && now - lastConnect >= 15000) {
    Serial.println("Retrying Wi-Fi. Check SSID, password and 2.4 GHz.");
    WiFi.reconnect();
    lastConnect = now;
  }
}
#endif

int16_t signedWord(const uint8_t *bytes) {
  return static_cast<int16_t>((uint16_t(bytes[0]) << 8) | bytes[1]);
}

void sample(uint32_t now) {
  // The 14 consecutive bytes include two temperature bytes between accel and gyro.
  uint8_t data[14];
  if (!readRegisters(imuAddress, 0x3B, data, sizeof(data))) {
    Serial.println("I2C read failed; checking sensor again");
    imuAddress = 0;
    return;
  }
  uint32_t seq = sequence++;
#if defined(ARDUINO_TUYA_T5AI_CORE)
  sendMotionBLE(seq, now, data);
#endif
  char packet[160];
  snprintf(packet, sizeof(packet), "MPU6050,%s,%lu,%lu,%.4f,%.4f,%.4f,%.2f,%.2f,%.2f",
           deviceId.c_str(), (unsigned long)seq, (unsigned long)now,
           signedWord(data) / 4096.0f, signedWord(data + 2) / 4096.0f,
           signedWord(data + 4) / 4096.0f, signedWord(data + 8) / 32.8f,
           signedWord(data + 10) / 32.8f, signedWord(data + 12) / 32.8f);
#if defined(ARDUINO_TUYA_T5AI_CORE)
  Serial.println(packet);
#else
  bool sent = false;
  if (connected && udp.beginPacket(PC_IP, PC_PORT)) {
    udp.print(packet);
    sent = udp.endPacket() == 1;
  }
  Serial.printf("%s | %s\n", packet, connected ? (sent ? "UDP sent" : "UDP send failed") : "serial only");
#endif
}

void setup() {
  Serial.begin(115200);
#if defined(ARDUINO_TUYA_T5AI_CORE)
  static_assert(BUTTON_BUILTIN == 29, "T5AI-Core centre switch must be on P29");
  beginLights();
  pinMode(BUTTON_BUILTIN, INPUT_PULLUP);
  pinMode(gripButtonPin, INPUT_PULLUP);
  Wire.setSDA(imuSda);
  Wire.setSCL(imuScl);
  Wire.begin();
  NW_MAC_S mac{};
  tkl_wifi_get_mac(WF_STATION, &mac);
  char address[18];
  snprintf(address, sizeof(address), "%02X:%02X:%02X:%02X:%02X:%02X",
           mac.mac[0], mac.mac[1], mac.mac[2], mac.mac[3], mac.mac[4], mac.mac[5]);
  deviceId = address;
  beginMotionBLE();
#else
  Wire.begin(SDA, SCL, 100000);
  WiFi.mode(WIFI_STA);
  deviceId = WiFi.macAddress();
  Serial.printf("Device %s, SDA=%u, SCL=%u\n", deviceId.c_str(), SDA, SCL);
#endif
  imuAddress = findImu();
  lastProbe = millis();
#if !defined(ARDUINO_TUYA_T5AI_CORE)
  if (WIFI_SSID[0]) {
    WiFi.setAutoReconnect(true);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    lastConnect = millis();
  } else {
    Serial.println("Serial only. Set wifi_config.h and upload to enable UDP.");
  }
#endif
}

void loop() {
  uint32_t now = millis();
#if defined(ARDUINO_TUYA_T5AI_CORE)
  if (advertiseAgain.exchange(false) && !connectedBLE.load()) BLEDEV::getAdvertising()->start();
  pollCenterButton(now);
  pollLights(now);
#else
  updateWifi(now);
#endif
  if (!imuAddress && now - lastProbe >= 2000) {
    lastProbe = now;
    imuAddress = findImu();
  } else if (imuAddress && now - lastSample >= SAMPLE_MS) {
    lastSample = now;
    sample(now);
  }
  delay(1);
}
