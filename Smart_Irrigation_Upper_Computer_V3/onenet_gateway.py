#!/usr/bin/env python3
"""Arduino UNO USB serial -> OneNET OneJSON MQTT 3.1.1 bridge.

Uses only the existing Arduino sketch's textual Serial output.
No pump actuation/remote command handling is provided by this gateway.
"""
from __future__ import annotations

import argparse
import base64
import configparser
import hashlib
import hmac
import json
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

try:
    import paho.mqtt.client as mqtt
    import serial
except ImportError as exc:
    print("缺少依赖，请运行：py -m pip install -r requirements.txt")
    raise SystemExit(2) from exc


BASE_DIR = Path(__file__).resolve().parent
PATTERN = re.compile(
    r"Temperature:\s*(?P<temp>-?\d+(?:\.\d+)?)\s*C\s*\|\s*"
    r"Humidity:\s*(?P<humidity>-?\d+(?:\.\d+)?)\s*%\s*\|\s*"
    r"Soil ADC:\s*(?P<soil>\d+)\b",
    flags=re.IGNORECASE,
)
PUMP_PATTERN = re.compile(r"\bPump:\s*(ON|OFF)\b", flags=re.IGNORECASE)


def parse_arduino_line(line: str) -> dict | None:
    """Parse the original Smart_Irrigation_Final_Test.ino logSerial() line."""
    match = PATTERN.search(line)
    pump = PUMP_PATTERN.search(line)
    if not match or not pump:
        return None
    temp = float(match.group("temp"))
    humidity = float(match.group("humidity"))
    adc = int(match.group("soil"))
    if not (-20 <= temp <= 80 and 0 <= humidity <= 100 and 0 <= adc <= 1023):
        print("[跳过] 数据超出物模型建议范围:", line)
        return None
    return {
        "air_temp": temp,
        "air_humidity": humidity,
        "soil_adc": adc,
        "pump_status": pump.group(1).upper() == "ON",
    }


def build_device_token(pid: str, name: str, device_key: str, ttl_seconds: int = 86400) -> str:
    """OneNET device-level token, per official HMAC token algorithm."""
    resource = f"products/{pid}/devices/{name}"
    expire_at = str(int(time.time()) + ttl_seconds)
    version = "2018-10-31"
    method = "sha256"
    canonical = "\n".join((expire_at, method, resource, version))
    try:
        key = base64.b64decode(device_key.strip(), validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError("Device Key 不是有效的 Base64；请从设备详情复制设备级密钥（不要复制产品 AccessKey）。") from exc
    signed = hmac.new(key, canonical.encode("utf-8"), hashlib.sha256).digest()
    signature = base64.b64encode(signed).decode("ascii")
    return (
        f"version={version}&res={quote(resource, safe='')}&et={expire_at}"
        f"&method={method}&sign={quote(signature, safe='')}"
    )


def read_config() -> configparser.ConfigParser:
    config_path = BASE_DIR / "config.ini"
    if not config_path.exists():
        raise FileNotFoundError(
            f"缺少 {config_path.name}。请复制 config.example.ini 为 config.ini，并填入设备信息。"
        )
    config = configparser.ConfigParser(interpolation=None)
    config.read(config_path, encoding="utf-8-sig")
    for section, keys in (("onenet", ("product_id", "device_name", "device_key")),
                          ("serial", ("port", "baudrate"))):
        if not config.has_section(section):
            raise ValueError(f"config.ini 缺少 [{section}] 段")
        for key in keys:
            if not config.get(section, key, fallback="").strip():
                raise ValueError(f"config.ini 缺少 {section}.{key}")
    if "填写" in config.get("onenet", "device_key"):
        raise ValueError("请在 config.ini 中填写真实设备级 Device Key")
    return config


class Gateway:
    def __init__(self, config: configparser.ConfigParser) -> None:
        self.product_id = config.get("onenet", "product_id").strip()
        self.device_name = config.get("onenet", "device_name").strip()
        self.device_key = config.get("onenet", "device_key").strip()
        self.serial_port = config.get("serial", "port").strip()
        self.baudrate = config.getint("serial", "baudrate")
        self.period = max(1.0, config.getfloat("serial", "upload_interval_seconds", fallback=5.0))
        self.host = config.get("onenet", "host", fallback="mqtts.heclouds.com").strip()
        self.port = config.getint("onenet", "port", fallback=1883)
        self.post_topic = f"$sys/{self.product_id}/{self.device_name}/thing/property/post"
        self.reply_topic = self.post_topic + "/reply"
        self.connected = threading.Event()
        self.mqtt_client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=self.device_name,
            protocol=mqtt.MQTTv311,
        )
        self.mqtt_client.username_pw_set(
            self.product_id,
            build_device_token(self.product_id, self.device_name, self.device_key),
        )
        self.mqtt_client.on_connect = self.on_connect
        self.mqtt_client.on_disconnect = self.on_disconnect
        self.mqtt_client.on_message = self.on_message
        self.sequence = 0
        self.last_publish_at = -1e9

    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            print("[MQTT] 已连接 OneNET，正在订阅平台上报回复...")
            client.subscribe(self.reply_topic, qos=1)
            self.connected.set()
        else:
            print(f"[MQTT] 连接遭拒绝: {reason_code}。核查 Product ID、Device Name、Device Key 与 Token。")
            self.connected.clear()

    def on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        self.connected.clear()
        if reason_code != 0:
            print(f"[MQTT] 连接中断: {reason_code}；尝试自动重连。")

    def on_message(self, client, userdata, message):
        if message.topic != self.reply_topic:
            return
        try:
            data = json.loads(message.payload.decode("utf-8"))
            code = data.get("code")
            message_id = data.get("id", "?")
            if code == 200:
                print(f"[OneNET] 平台已接受属性上报 id={message_id} (code=200)")
            else:
                print(f"[OneNET] 平台拒绝属性上报 id={message_id}: {data}")
        except (ValueError, UnicodeError):
            print("[OneNET] 无法解析平台回复:", repr(message.payload[:200]))

    def connect(self) -> None:
        print(f"[MQTT] 正在连接 {self.host}:{self.port} ...")
        self.mqtt_client.connect(self.host, self.port, keepalive=60)
        self.mqtt_client.loop_start()
        if not self.connected.wait(15):
            raise TimeoutError("15 秒内未连接成功。检查网络、MQTT 参数和设备密钥。")

    def publish(self, values: dict) -> None:
        self.sequence = (self.sequence + 1) % 1_000_000_000
        msg_id = str(self.sequence)
        ts_ms = int(time.time() * 1000)
        payload = {
            "id": msg_id,
            "version": "1.0",
            "method": "thing.property.post",
            "params": {name: {"value": value, "time": ts_ms} for name, value in values.items()},
        }
        info = self.mqtt_client.publish(
            self.post_topic,
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
            qos=1,
        )
        if info.rc == mqtt.MQTT_ERR_SUCCESS:
            print(f"[已发送，待平台确认] id={msg_id} {values}")
        else:
            print(f"[MQTT] 发送失败 rc={info.rc}")

    def run_serial_only(self) -> None:
        print(f"[串口] 只读测试: {self.serial_port}, {self.baudrate} baud（Ctrl+C 退出）")
        with serial.Serial(self.serial_port, self.baudrate, timeout=1) as ser:
            time.sleep(2)  # UNO serial opening often resets the board
            while True:
                raw = ser.readline().decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                values = parse_arduino_line(raw)
                if values:
                    print("[解析成功]", values)
                elif "Temperature:" in raw:
                    print("[格式未匹配]", raw)

    def run(self) -> None:
        self.connect()
        print(f"[串口] 正在打开 {self.serial_port} @ {self.baudrate} baud ...")
        with serial.Serial(self.serial_port, self.baudrate, timeout=1) as ser:
            time.sleep(2)
            print("[运行中] 串口读数 -> OneNET（Ctrl+C 停止）。自动浇水由 Arduino 程序独立决定，此网关不控制水泵。")
            while True:
                raw = ser.readline().decode("utf-8", errors="replace").strip()
                if not raw:
                    continue
                values = parse_arduino_line(raw)
                if values is None:
                    if "Temperature:" in raw:
                        print("[串口格式不匹配]", raw)
                    continue
                now = time.monotonic()
                if now - self.last_publish_at < self.period:
                    continue
                self.last_publish_at = now
                if not self.connected.is_set():
                    print("[暂不上传] MQTT 未连接")
                    continue
                self.publish(values)

    def close(self) -> None:
        self.mqtt_client.disconnect()
        self.mqtt_client.loop_stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Arduino UNO USB -> OneNET MQTT OneJSON gateway")
    parser.add_argument("--serial-only", action="store_true", help="仅验证串口解析，不连接云端")
    parser.add_argument("--check", action="store_true", help="仅验证 OneNET 登录，暂不上传数据")
    args = parser.parse_args()
    try:
        config = read_config()
        gateway = Gateway(config)
        if args.serial_only:
            gateway.run_serial_only()
            return 0
        try:
            if args.check:
                gateway.connect()
                print("[成功] OneNET 连接正常。请到设备管理页确认设备已在线。")
                return 0
            gateway.run()
        finally:
            gateway.close()
    except KeyboardInterrupt:
        print("\n已停止。")
        return 0
    except (OSError, ValueError, TimeoutError, serial.SerialException) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
