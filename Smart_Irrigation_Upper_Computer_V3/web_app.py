#!/usr/bin/env python3
"""Smart irrigation upper computer with local plant chat sessions.
One owner of Arduino COM, OneNET reporting, SQLite and optional DeepSeek advisory API.
Binds to 127.0.0.1 only. AI routes never send commands to the pump.
"""
from __future__ import annotations

import csv
import io
import json
import os
import uuid
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import sqlite3
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import serial
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from onenet_gateway import Gateway, parse_arduino_line, read_config
from onenet_http import OneNETHTTPError, get_status as get_onenet_http_status

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "irrigation_data.sqlite3"
HTML_PATH = ROOT / "dashboard.html"
ASSETS_DIR = ROOT / "assets"
AIR_HUMIDITY_TRIGGER_PERCENT = 30.0


def connect_db() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def initialize_database() -> None:
    with connect_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS measurements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                air_temp REAL NOT NULL,
                air_humidity REAL NOT NULL,
                soil_adc INTEGER NOT NULL,
                pump_status INTEGER NOT NULL
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_measurements_ts ON measurements(ts)")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS plant_conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                species TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS plant_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('user','assistant')),
                content TEXT NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES plant_conversations(id) ON DELETE CASCADE
            )"""
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plant_messages_conversation ON plant_messages(conversation_id, id)")


def insert_measurement(ts: float, vals: dict[str, Any]) -> None:
    with connect_db() as conn:
        conn.execute(
            "INSERT INTO measurements (ts,air_temp,air_humidity,soil_adc,pump_status) "
            "VALUES (?,?,?,?,?)",
            (ts, vals["air_temp"], vals["air_humidity"], vals["soil_adc"], int(vals["pump_status"])),
        )


class TrackedGateway(Gateway):
    """Reuses tested OneNET authentication/publishing logic; records reply acknowledgments."""

    def __init__(self, config, service: "UpperComputer"):
        self.service = service
        super().__init__(config)

    def on_connect(self, client, userdata, flags, reason_code, properties):
        super().on_connect(client, userdata, flags, reason_code, properties)
        self.service.note_cloud_connection(reason_code == 0)

    def on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        super().on_disconnect(client, userdata, disconnect_flags, reason_code, properties)
        self.service.note_cloud_connection(False)

    def on_message(self, client, userdata, message):
        if message.topic == self.reply_topic:
            try:
                body = json.loads(message.payload.decode("utf-8"))
                code = body.get("code")
                if code == 200:
                    self.service.note_ack(True, None)
                else:
                    self.service.note_ack(False, f"OneNET 拒绝上报: {body}")
            except (ValueError, UnicodeError) as exc:
                self.service.note_ack(False, f"回复解析失败: {exc}")
        super().on_message(client, userdata, message)


class UpperComputer:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.threads: list[threading.Thread] = []
        self.events: deque[dict[str, Any]] = deque(maxlen=50)
        self.latest: dict[str, Any] | None = None
        self.last_serial_at: float | None = None
        self.last_cloud_ack_at: float | None = None
        self.serial_connected = False
        self.cloud_connected = False
        self.serial_error: str | None = None
        self.cloud_error: str | None = None
        self.serial_port = ""
        self.device_name = ""
        self.period = 5.0
        self.gateway: TrackedGateway | None = None
        self.config = None
        self.started = False

    def event(self, level: str, message: str) -> None:
        with self.lock:
            self.events.appendleft({"ts": time.time(), "level": level, "message": message})
        print(f"[{level}] {message}", flush=True)

    def note_cloud_connection(self, ok: bool) -> None:
        with self.lock:
            self.cloud_connected = ok
            if ok:
                self.cloud_error = None
        self.event("成功" if ok else "提示", "OneNET MQTT 已连接" if ok else "OneNET MQTT 已断开")

    def note_ack(self, success: bool, reason: str | None) -> None:
        with self.lock:
            if success:
                self.last_cloud_ack_at = time.time()
                self.cloud_error = None
            else:
                self.cloud_error = reason
        if not success:
            self.event("错误", reason or "OneNET 上报失败")

    def start(self) -> None:
        if self.started:
            return
        initialize_database()
        self.config = read_config()  # Reads the user's existing *local* config.ini
        self.serial_port = self.config.get("serial", "port").strip()
        self.device_name = self.config.get("onenet", "device_name").strip()
        self.period = max(1.0, self.config.getfloat("serial", "upload_interval_seconds", fallback=5.0))
        self.gateway = TrackedGateway(self.config, self)
        self.stop_event.clear()
        self.threads = [
            threading.Thread(target=self._serial_loop, name="arduino-serial", daemon=True),
            threading.Thread(target=self._mqtt_loop, name="onenet-mqtt", daemon=True),
        ]
        self.started = True
        for thread in self.threads:
            thread.start()
        self.event("提示", f"上位机已启动，串口={self.serial_port}，仅本机可访问，水泵控制禁用")

    def _serial_loop(self) -> None:
        assert self.config is not None
        baudrate = self.config.getint("serial", "baudrate")
        last_saved = 0.0
        last_sent = 0.0
        while not self.stop_event.is_set():
            try:
                with serial.Serial(self.serial_port, baudrate, timeout=1) as port:
                    with self.lock:
                        self.serial_connected = True
                        self.serial_error = None
                    self.event("成功", f"Arduino 串口 {self.serial_port} 已连接")
                    # UNO often resets when its serial port is opened.
                    if self.stop_event.wait(2.0):
                        break
                    port.reset_input_buffer()
                    while not self.stop_event.is_set():
                        raw = port.readline()
                        if not raw:
                            continue
                        line = raw.decode("utf-8", errors="replace").strip()
                        values = parse_arduino_line(line)
                        if values is None:
                            continue  # Ignore startup banners and partial lines.
                        now = time.time()
                        with self.lock:
                            self.latest = {**values, "ts": now}
                            self.last_serial_at = now
                        if now - last_saved >= self.period:
                            try:
                                insert_measurement(now, values)
                            except sqlite3.Error as exc:
                                self.event("错误", f"SQLite 写入失败: {exc}")
                            last_saved = now
                        gateway = self.gateway
                        if gateway and gateway.connected.is_set() and now - last_sent >= self.period:
                            try:
                                gateway.publish(values)
                                last_sent = now
                            except Exception as exc:
                                self.event("错误", f"MQTT 发布异常: {exc}")
            except (OSError, serial.SerialException) as exc:
                with self.lock:
                    self.serial_error = str(exc)
                self.event("错误", f"串口异常: {exc}。检查 USB 连接及 COM 端口是否被占用")
            finally:
                with self.lock:
                    self.serial_connected = False
            self.stop_event.wait(3.0)

    def _mqtt_loop(self) -> None:
        gateway = self.gateway
        if gateway is None:
            return
        while not self.stop_event.is_set():
            try:
                gateway.connect()
                while not self.stop_event.is_set():
                    self.stop_event.wait(0.5)
                break
            except (OSError, ValueError, TimeoutError) as exc:
                with self.lock:
                    self.cloud_error = str(exc)
                    self.cloud_connected = False
                self.event("错误", f"OneNET 连接失败: {exc}；稍后自动重试")
                try:
                    gateway.close()
                except Exception:
                    pass
                # Recreate MQTT client to avoid duplicate network loops after a failed attempt.
                self.gateway = gateway = TrackedGateway(self.config, self)
                self.stop_event.wait(10.0)
        try:
            gateway.close()
        except Exception:
            pass

    def stop(self) -> None:
        self.stop_event.set()
        for thread in self.threads:
            thread.join(timeout=4.0)
        self.started = False

    def status(self) -> dict[str, Any]:
        with self.lock:
            now = time.time()
            serial_fresh = self.serial_connected and bool(
                self.last_serial_at and (now - self.last_serial_at < 20)
            )
            humidity = self.latest.get("air_humidity") if self.latest else None
            auto_triggered = bool(
                serial_fresh and isinstance(humidity, (int, float))
                and humidity < AIR_HUMIDITY_TRIGGER_PERCENT
            )
            return {
                "auto_pump": {
                    "triggered": auto_triggered,
                    "threshold": AIR_HUMIDITY_TRIGGER_PERCENT,
                    "mode": "simulation",
                    "hardware_actuation_enabled": False,
                    "data_fresh": serial_fresh,
                },
                "device_name": self.device_name,
                "serial": {
                    "connected": serial_fresh,
                    "port": self.serial_port,
                    "last_received": self.last_serial_at,
                    "error": self.serial_error,
                },
                "onenet": {
                    "connected": self.cloud_connected,
                    "last_accepted": self.last_cloud_ack_at,
                    "error": self.cloud_error,
                },
                "latest": dict(self.latest) if self.latest else None,
                "samples": get_total_count(),
                "pump_control_enabled": False,
            }

    def get_events(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.events)


service = UpperComputer()


def get_total_count() -> int:
    with connect_db() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM measurements").fetchone()[0])


def history(minutes: int, limit: int = 5000) -> list[dict[str, Any]]:
    cutoff = time.time() - minutes * 60
    with connect_db() as conn:
        # Sample the whole requested time range rather than only returning the latest N rows.
        count = int(conn.execute("SELECT COUNT(*) FROM measurements WHERE ts >= ?", (cutoff,)).fetchone()[0])
        stride = max(1, (count + limit - 1) // limit)
        rows = conn.execute(
            "SELECT ts, air_temp, air_humidity, soil_adc, pump_status "
            "FROM measurements WHERE ts >= ? AND id % ? = 0 ORDER BY ts ASC",
            (cutoff, stride),
        ).fetchall()
    return [dict(row) for row in rows]


@asynccontextmanager
async def lifespan(app: FastAPI):
    service.start()
    try:
        yield
    finally:
        service.stop()


app = FastAPI(title="Arduino 智能灌溉上位机", version="3.0.0", lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=ASSETS_DIR), name="assets")


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(HTML_PATH, media_type="text/html; charset=utf-8")


@app.get("/api/status")
def status():
    return service.status()


@app.get("/api/onenet/status")
def onenet_status():
    try:
        return get_onenet_http_status()
    except OneNETHTTPError as exc:
        raise HTTPException(status_code=exc.status_code,
                            detail={"code": exc.code, "message": str(exc)}) from None


@app.get("/api/history")
def get_history(minutes: int = Query(60, ge=1, le=10080)):
    return {"minutes": minutes, "data": history(minutes)}


@app.get("/api/events")
def get_events():
    return {"events": service.get_events()}


@app.get("/api/export.csv")
def export_csv(minutes: int = Query(1440, ge=1, le=10080)):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["time_local", "air_temp_c", "air_humidity_percent", "soil_adc_raw", "pump_status"])
    for row in history(minutes, limit=200000):
        dt = datetime.fromtimestamp(row["ts"]).strftime("%Y-%m-%d %H:%M:%S")
        writer.writerow([dt, row["air_temp"], row["air_humidity"], row["soil_adc"], bool(row["pump_status"])])
    csv_text = "\ufeff" + output.getvalue()  # BOM helps Excel display Chinese text.
    filename = f"irrigation_{datetime.now():%Y%m%d_%H%M%S}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )



# -------------------------- Plant AI conversations --------------------------
# The browser never receives the DeepSeek API key. The API remains loopback-only.
DEEPSEEK_ENDPOINT = "https://api.deepseek.com/chat/completions"
ai_send_lock = threading.Lock()


def ai_config() -> tuple[str, str]:
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    model = os.environ.get("DEEPSEEK_MODEL", "").strip()
    cfg = service.config
    if cfg and cfg.has_section("deepseek"):
        key = key or cfg.get("deepseek", "api_key", fallback="").strip()
        model = model or cfg.get("deepseek", "model", fallback="").strip()
    if key.startswith("填写") or key.lower() in {"your_api_key", "sk-xxx", "none"}:
        key = ""
    return key, model or "deepseek-flash"


def find_conversation(conversation_id: str) -> dict[str, Any]:
    with connect_db() as conn:
        row = conn.execute(
            "SELECT * FROM plant_conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="未找到对应的植物会话")
    return dict(row)


def conversation_messages(conversation_id: str) -> list[dict[str, Any]]:
    with connect_db() as conn:
        rows = conn.execute(
            "SELECT id, role, content, created_at FROM plant_messages "
            "WHERE conversation_id=? ORDER BY id ASC", (conversation_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def sensor_context() -> str:
    state = service.status()
    if not state["serial"]["connected"] or not state["latest"]:
        return "当前 Arduino 串口没有新鲜数据，不应假设任何温湿度数值。"
    d = state["latest"]
    t = datetime.fromtimestamp(d["ts"]).strftime("%Y-%m-%d %H:%M:%S")
    info = (
        f"监测时间：{t}；环境温度：{d['air_temp']:.1f} ℃；"
        f"空气相对湿度：{d['air_humidity']:.1f}%；"
        f"土壤传感器 ADC 原始值：{d['soil_adc']}（尚未校准/可能故障，"
        "不允许将其转换为土壤湿度百分比）；"
        f"Arduino 上报的水泵状态：{'开' if d['pump_status'] else '关'}。"
    )
    # Shared physical sensor: readings cannot automatically be attributed to each chat's plant.
    try:
        with connect_db() as conn:
            row = conn.execute(
                "SELECT MIN(air_temp),MAX(air_temp),AVG(air_temp),"
                "MIN(air_humidity),MAX(air_humidity),AVG(air_humidity),COUNT(*) "
                "FROM measurements WHERE ts>=?", (time.time()-3600,)
            ).fetchone()
        if row and row[6] and row[6] >= 2:
            info += (
                f" 最近一小时 {row[6]} 条本地采样：温度范围 {row[0]:.1f}–{row[1]:.1f} ℃"
                f"、均值 {row[2]:.1f} ℃；湿度范围 {row[3]:.1f}–{row[4]:.1f}%"
                f"、均值 {row[5]:.1f}%。"
            )
    except sqlite3.Error:
        pass
    return info


def ask_deepseek(messages: list[dict[str, str]], key: str, model: str) -> str:
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "stream": False,
        "thinking": {"type": "disabled"},
        "max_tokens": 1100,
    }, ensure_ascii=False).encode("utf-8")
    req = Request(DEEPSEEK_ENDPOINT, data=payload, method="POST", headers={
        "Authorization": "Bearer " + key,
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "SmartIrrigationUpperComputer/3.0",
    })
    try:
        with urlopen(req, timeout=75) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        # Do not echo request headers or key into the API response/log.
        labels = {400: "请求参数错误（检查模型名）", 401: "API Key 无效",
                  402: "DeepSeek 账户余额不足", 403: "服务拒绝访问",
                  429: "请求过于频繁", 500: "DeepSeek 服务暂时异常",
                  503: "DeepSeek 服务繁忙"}
        raise HTTPException(status_code=502, detail=f"DeepSeek 请求失败（HTTP {exc.code}）：{labels.get(exc.code, '请稍后重试')}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise HTTPException(status_code=502, detail="无法连接 DeepSeek API，请检查网络、代理设置或稍后重试") from exc
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="DeepSeek 返回了无法解析的数据") from exc
    try:
        answer = data["choices"][0]["message"]["content"]
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("empty assistant response")
        return answer.strip()
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="DeepSeek 未返回有效分析内容") from exc


class NewConversation(BaseModel):
    title: str = Field(min_length=1, max_length=60)
    species: str = Field(default="", max_length=80)
    location: str = Field(default="", max_length=100)
    notes: str = Field(default="", max_length=1500)


class RenameConversation(BaseModel):
    title: str = Field(min_length=1, max_length=60)


class NewMessage(BaseModel):
    content: str = Field(min_length=1, max_length=3500)


@app.get("/api/ai/status")
def ai_status():
    key, model = ai_config()
    return {"configured": bool(key), "model": model}


@app.get("/api/ai/conversations")
def list_ai_conversations():
    with connect_db() as conn:
        rows = conn.execute(
            """SELECT c.id,c.title,c.species,c.location,c.notes,c.created_at,c.updated_at,
               (SELECT COUNT(*) FROM plant_messages m WHERE m.conversation_id=c.id) AS message_count
               FROM plant_conversations c ORDER BY c.updated_at DESC"""
        ).fetchall()
    return {"conversations": [dict(row) for row in rows]}


@app.post("/api/ai/conversations", status_code=201)
def create_ai_conversation(body: NewConversation):
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="请填写植物或会话名称")
    cid = uuid.uuid4().hex
    now = time.time()
    with connect_db() as conn:
        conn.execute(
            "INSERT INTO plant_conversations(id,title,species,location,notes,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (cid, title, body.species.strip(), body.location.strip(), body.notes.strip(), now, now),
        )
    return find_conversation(cid)


@app.get("/api/ai/conversations/{conversation_id}")
def get_ai_conversation(conversation_id: str):
    return {"conversation": find_conversation(conversation_id),
            "messages": conversation_messages(conversation_id)}


@app.patch("/api/ai/conversations/{conversation_id}")
def rename_ai_conversation(conversation_id: str, body: RenameConversation):
    find_conversation(conversation_id)
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="会话名不能为空")
    with connect_db() as conn:
        conn.execute("UPDATE plant_conversations SET title=?,updated_at=? WHERE id=?",
                     (title, time.time(), conversation_id))
    return find_conversation(conversation_id)


@app.delete("/api/ai/conversations/{conversation_id}")
def delete_ai_conversation(conversation_id: str):
    find_conversation(conversation_id)
    with connect_db() as conn:
        conn.execute("DELETE FROM plant_conversations WHERE id=?", (conversation_id,))
    return {"ok": True}


@app.post("/api/ai/conversations/{conversation_id}/messages")
def send_ai_message(conversation_id: str, body: NewMessage):
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="请输入分析问题")
    key, model = ai_config()
    if not key:
        raise HTTPException(status_code=503, detail="尚未配置 DeepSeek API Key，请在 config.ini 的 [deepseek] 中填写")
    # One local operator; serialize requests so conversations cannot interleave unexpectedly.
    if not ai_send_lock.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="上一条分析还在处理，请完成后再发送")
    try:
        session = find_conversation(conversation_id)
        existing = conversation_messages(conversation_id)
        sys_prompt = (
            "你是面向家庭盆栽与小型智能灌溉原型的植物养护分析助手。"
            "回答必须使用简洁、实用的中文，按具体植物品种说明建议；不确定时明确指出。"
            "不要声称仅凭温湿度能够诊断植株病害、营养不足或根系状态；"
            "结合用户提供的叶片、浇水习惯、光照等观察信息做条件性分析。"
            "不要把未经校准的土壤 ADC 值理解成真实湿度。"
            "所有会话共用同一个 Arduino 监测站；环境数据未必代表会话中的植物所在位置，"
            "位置不一致时必须提醒。不要发送设备控制指令，也不要承诺已经开启水泵。\n"
            f"当前植物会话：{session['title']}\n"
            f"植物品种：{session['species'] or '未填写'}\n"
            f"摆放位置：{session['location'] or '未填写'}\n"
            f"补充情况：{session['notes'] or '无'}\n"
            f"共享监测站数据：{sensor_context()}"
        )
        api_messages = [{"role": "system", "content": sys_prompt}]
        api_messages.extend(
            {"role": m["role"], "content": m["content"]}
            for m in existing[-20:]
        )
        api_messages.append({"role": "user", "content": content})
        answer = ask_deepseek(api_messages, key, model)
        now = time.time()
        with connect_db() as conn:
            conn.execute("INSERT INTO plant_messages(conversation_id,role,content,created_at) "
                         "VALUES (?,?,?,?)", (conversation_id, "user", content, now))
            conn.execute("INSERT INTO plant_messages(conversation_id,role,content,created_at) "
                         "VALUES (?,?,?,?)", (conversation_id, "assistant", answer, now+0.001))
            conn.execute("UPDATE plant_conversations SET updated_at=? WHERE id=?",
                         (now, conversation_id))
        return {"answer": answer, "model": model,
                "conversation": find_conversation(conversation_id)}
    finally:
        ai_send_lock.release()


if __name__ == "__main__":
    print("打开浏览器访问 http://127.0.0.1:8000")
    print("注意：不要同时运行原 onenet_gateway.py 或 Arduino IDE 串口监视器。")
    uvicorn.run(app, host="127.0.0.1", port=8000, reload=False, workers=1, log_level="warning")
