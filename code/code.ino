
#define RELAY_PIN 9

// 当前先按高电平触发测试
const int RELAY_ON = HIGH;
const int RELAY_OFF = LOW;

void setup() {
  // 上电后默认关闭继电器
  digitalWrite(RELAY_PIN, RELAY_OFF);
  pinMode(RELAY_PIN, OUTPUT);

  Serial.begin(9600);
  Serial.println("Relay Test Started");
}

void loop() {
  // 开启继电器
  Serial.println("Relay ON");

  digitalWrite(RELAY_PIN, RELAY_ON);
  delay(2000);

  // 关闭继电器
  Serial.println("Relay OFF");

  digitalWrite(RELAY_PIN, RELAY_OFF);
  delay(3000);
}
