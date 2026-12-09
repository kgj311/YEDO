#pragma once

#include <BLEDEV.h>
#include <atomic>
#include <cstring>
#include <tkl_timer.h>

// TuyaOpen 1.2.6 takes UUID bytes in ATT (little-endian) order.
// Canonical service / sample UUIDs end in 0001 / 0002, respectively.
constexpr char motionService[] = "0100A4DE2756B795844D8B7BBAC58BCA";
constexpr char motionSample[]  = "0200A4DE2756B795844D8B7BBAC58BCA";
constexpr char lightControl[]  = "0300A4DE2756B795844D8B7BBAC58BCA";
constexpr unsigned motorPin = 23, greenPin = 25, redPin = 26;
constexpr unsigned lampTickUs = 80, motorPulseUs = 120000;
constexpr uint32_t heartbeatTimeoutMs = 4500;
constexpr unsigned gripButtonPin = 24;
#ifndef BATON_RGB_ACTIVE_LOW
#define BATON_RGB_ACTIVE_LOW 0  // Field baton: common at GND.
#endif
#if BATON_RGB_ACTIVE_LOW == 2
#include <driver/gpio.h>
#endif
static constexpr auto lightOn = BATON_RGB_ACTIVE_LOW == 1 ? LOW : HIGH;
static constexpr auto lightOff = BATON_RGB_ACTIVE_LOW == 1 ? HIGH : LOW;
static BLECharacteristic* samples;
static std::atomic<bool> connectedBLE{false};
static std::atomic<bool> advertiseAgain{false};
static std::atomic<bool> hostSeen{false};
enum class MotorCommand : uint32_t { none, stop, pulse };
static std::atomic<MotorCommand> motorCommand{MotorCommand::none};
static std::atomic<bool> linkReset{false};
static bool feedbackTimerReady = false;
static std::atomic<uint32_t> hostTick{0}, requestedHit{0};

class MotionCallbacks : public BLEServerCallbacks {
  void onConnect() override { connectedBLE.store(true); }
  void onDisconnect() override {
    connectedBLE.store(false);
    hostSeen.store(false);
    motorCommand.store(MotorCommand::stop);
    linkReset.store(true);
    requestedHit.store(0);
    advertiseAgain.store(true);
  }
  void onwrite(uint8_t* data, uint16_t len) override {
    if (len != 6 || data[1] != 1 || !connectedBLE.load()) return;
    uint32_t id;
    memcpy(&id, data + 2, sizeof(id));
    if (data[0] == 'P' && id == 0) {
      hostTick.store(millis());
      hostSeen.store(true);
    } else if (data[0] == 'H' && id && hostSeen.load() &&
               millis() - hostTick.load() < heartbeatTimeoutMs) {
      requestedHit.store(id);
    }
  }
};

static void beginMotionBLE() {
  static MotionCallbacks callbacks;
  BLEDEV::init();
  BLEServer* server = BLEDEV::createServer();
  server->setCallbacks(&callbacks);
  BLEService* service = server->createService(motionService);
  samples = service->createCharacteristic(motionSample, BLECharacteristic::PROPERTY_NOTIFY);
  service->createCharacteristic(lightControl, BLECharacteristic::PROPERTY_WRITE);
  // The library initially reserves six entries, including uninitialized slots.
  BLEService::ble_service->char_num = BLEService::char_index;
  service->start();
  uint8_t adv[] = {2, 0x01, 0x06, 10, 0x09, 'B','a','t','o','n','-','I','M','U'};
  BLEAdvertising* radio = BLEDEV::getAdvertising();
  radio->setAdvertisementData(adv, sizeof(adv));
  radio->start();
}

constexpr unsigned pwmSteps = 64;
static std::atomic<uint32_t> lampSetting{0}, lampFrames{0};

static void driveLamp(unsigned pin, bool enabled, bool positive) {
#if BATON_RGB_ACTIVE_LOW == 2
  // Legacy dual-polarity build: leave the inactive die floating.
  auto gpio = static_cast<gpio_id_t>(pin);
  if (enabled) {
    digitalWrite(pin, positive ? HIGH : LOW);
    bk_gpio_enable_output(gpio);
  } else {
    bk_gpio_disable_output(gpio);
  }
#else
  (void)positive;
  digitalWrite(pin, enabled ? lightOn : lightOff);
#endif
}

// Both LEDs share this timer; P26 has no Arduino hardware PWM mapping.
static void lampTimerTick(void*) {
  static unsigned phase = 0, previousPin = 0;
  static unsigned motorTicks = 0;
  static uint32_t setting = 0;
  static bool positive = false;
  // Time the pulse here so a slow I2C probe or a busy loop cannot stretch it.
  if (motorTicks && (--motorTicks == 0 || !connectedBLE.load() || !hostSeen.load())) {
    motorTicks = 0;
    digitalWrite(motorPin, LOW);
  }
  if (phase == 0) {
    const auto command = motorCommand.exchange(MotorCommand::none);
    if (command == MotorCommand::stop && motorTicks) {
      motorTicks = 0;
      digitalWrite(motorPin, LOW);
    } else if (command == MotorCommand::pulse && connectedBLE.load() && hostSeen.load()) {
      motorTicks = motorPulseUs / lampTickUs;
      digitalWrite(motorPin, HIGH);
    }
    setting = lampSetting.load(std::memory_order_relaxed);
    lampFrames.fetch_add(1, std::memory_order_relaxed);
    positive = !positive;
  }
  const unsigned pin = phase < (setting & 0xff) ? setting >> 8 : 0;
  if (pin != previousPin || (phase == 0 && pin)) {
    if (previousPin && previousPin != pin) driveLamp(previousPin, false, positive);
    if (pin) driveLamp(pin, true, positive);
    previousPin = pin;
  }
  phase = (phase + 1) % pwmSteps;
}

static void beginLights() {
  pinMode(motorPin, OUTPUT);  // T5 OUTPUT initializes low; V919 IN is active high.
  digitalWrite(motorPin, LOW);
  for (unsigned pin : {redPin, greenPin}) {
    pinMode(pin, OUTPUT);
    driveLamp(pin, false, false);
  }
  TUYA_TIMER_BASE_CFG_T config{TUYA_TIMER_MODE_PERIOD, lampTimerTick, nullptr};
  // The T5 application processor exposes timer channels 3, 4 and 5 (mask 0x38).
  constexpr auto timer = TUYA_TIMER_NUM_4;
  feedbackTimerReady = tkl_timer_init(timer, &config) == OPRT_OK &&
                       tkl_timer_start(timer, lampTickUs) == OPRT_OK;
  if (!feedbackTimerReady) {
    Serial.println("RGB PWM timer failed");
  }
}

static unsigned breathingDuty(uint32_t elapsed) {
  unsigned t = elapsed % 3000;
  if (t > 1500) t = 3000 - t;
  const unsigned u = t * 256 / 1500;
  const unsigned smooth = u*u*(768 - 2*u); // smoothstep scaled by 256 cubed
  return 1 + ((47*smooth + (1u << 23)) >> 24);
}

static void confirmHit(uint32_t id, uint32_t now) {
  uint8_t frame[10] = {'L', 1};
  memcpy(frame + 2, &id, 4);
  memcpy(frame + 6, &now, 4);
  samples->setValue(frame, sizeof(frame));
  samples->notify();
}

static void pollLights(uint32_t now) {
  static bool online = false;
  static uint32_t since = 0, active = 0, accepted = 0, completed = 0, completedMs = 0, started = 0;
  const uint32_t lastPing = hostTick.load();
  // The BLE callback can run after loop() captured 'now'.
  const bool ready = connectedBLE.load() && hostSeen.load() && millis() - lastPing < heartbeatTimeoutMs;
  const bool newLink = linkReset.exchange(false);
  if (newLink || ready != online) {
    online = ready;
    since = now;
    active = 0;
    motorCommand.store(MotorCommand::stop);
    if (newLink) accepted = completed = 0;
    Serial.println(online ? "RGB host online" : "RGB host offline");
  }
  const uint32_t request = requestedHit.exchange(0);
  if (ready && feedbackTimerReady && request) {
    if (request == completed) {
      confirmHit(request, completedMs);  // Replay the original completion, without another pulse.
    } else if (!active && request > accepted) {
      active = accepted = request;  // The receiver numbers hits monotonically per BLE link.
      started = now;
      motorCommand.store(MotorCommand::pulse);
    }
  }
  unsigned pin = online ? greenPin : redPin;
  unsigned duty = breathingDuty(now - since);
  if (active) {
    const uint32_t t = now - started;
    pin = greenPin;
    duty = ((t >= 35 && t < 85) || (t >= 130 && t < 180)) ? pwmSteps : 0;
    if (t >= 220) {
      completed = active;
      active = 0;
      since = now;
      completedMs = now;
      confirmHit(completed, completedMs);
    }
  }
  lampSetting.store((pin << 8) | duty, std::memory_order_relaxed);
  if (Serial.available() && Serial.read() == '?') {
    char report[96];
    snprintf(report, sizeof(report), "RGB pin=%u duty=%u/64 frames=%lu ms=%lu P24=%d P29=%d", pin, duty,
             (unsigned long)lampFrames.load(), (unsigned long)now,
             int(digitalRead(gripButtonPin)), int(digitalRead(BUTTON_BUILTIN)));
    Serial.println(report);
  }
}

// Same characteristic as the IMU. Legacy receivers already ignore short frames.
static void pollCenterButton(uint32_t now) {
  static bool inhibited = false, confirmed = false, lastLow = false;
  static uint8_t releases = 0;
  static uint32_t edgeMs = 0, lastReport = 0;
  const bool low = digitalRead(gripButtonPin) == LOW || digitalRead(BUTTON_BUILTIN) == LOW;
  if (low != lastLow) {
    edgeMs = now;
    lastLow = low;
  }
  const bool before = inhibited;
  if (low) {
    inhibited = true;  // Suppress gestures even during contact bounce.
    if (now - edgeMs >= 25) confirmed = true;
  } else if (inhibited && now - edgeMs >= 25) {
    inhibited = false;
    if (confirmed) ++releases;
    confirmed = false;
  }
  if (!connectedBLE.load() || (before == inhibited && now - lastReport < 200)) return;
  uint8_t frame[8] = {'B', 1, uint8_t(inhibited), releases};
  memcpy(frame + 4, &now, 4);
  samples->setValue(frame, sizeof(frame));
  samples->notify();
  lastReport = now;
}

static void sendMotionBLE(uint32_t sequence, uint32_t ms, const uint8_t* registers) {
  if (!connectedBLE.load()) return;
  // 20 bytes fit the default ATT MTU. Keep the MPU's native big-endian words.
  uint8_t frame[20];
  memcpy(frame, &sequence, 4);
  memcpy(frame + 4, &ms, 4);
  memcpy(frame + 8, registers, 6);
  memcpy(frame + 14, registers + 8, 6);
  samples->setValue(frame, sizeof(frame));
  samples->notify();
}
