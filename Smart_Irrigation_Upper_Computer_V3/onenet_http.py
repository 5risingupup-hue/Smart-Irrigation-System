"""Read-only OneNET HTTP property query; independent of MQTT and serial I/O."""
from __future__ import annotations

import base64
import configparser
import hmac
import http.client
import json
import math
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


QUERY_URL = "https://iot-api.heclouds.com/thingmodel/query-device-property"
CONFIG_PATH = Path(__file__).resolve().with_name("config.ini")
CORE_PROPERTIES = ("air_temp", "air_humidity", "soil_adc", "pump_status")


class OneNETHTTPError(Exception):
    """Only fixed, public-safe messages may be passed to this exception."""

    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class HTTPConfig:
    user_access_key: str = field(repr=False)
    user_id: str = "556701"
    product_id: str = "w565GXswJw"
    device_name: str = "Arduino_UNO_01"
    timeout_seconds: float = 10.0
    stale_after_seconds: float = 60.0


def load_config(path: Path = CONFIG_PATH) -> HTTPConfig:
    """Read only the independent section, never reuse/modify MQTT credentials."""
    cfg = configparser.ConfigParser(interpolation=None)
    try:
        cfg.read(path, encoding="utf-8-sig")
        section = "onenet_http"
        key = os.environ.get("ONENET_USER_ACCESS_KEY", "").strip()
        key = key or cfg.get(section, "user_access_key", fallback="").strip()
        if not key:
            raise OneNETHTTPError(
                "configuration_missing",
                "请设置 ONENET_USER_ACCESS_KEY 或 config.ini 的 [onenet_http].user_access_key",
                503,
            )
        values = {
            name: cfg.get(section, name, fallback=default).strip()
            for name, default in (("user_id", "556701"), ("product_id", "w565GXswJw"),
                                  ("device_name", "Arduino_UNO_01"))
        }
        timeout = cfg.getfloat(section, "timeout_seconds", fallback=10.0)
        stale = cfg.getfloat(section, "stale_after_seconds", fallback=60.0)
        if (not all(values.values()) or not math.isfinite(timeout) or not 0 < timeout <= 60
                or not math.isfinite(stale) or stale <= 0):
            raise ValueError
        return HTTPConfig(key, **values, timeout_seconds=timeout, stale_after_seconds=stale)
    except (configparser.Error, OSError, UnicodeError, ValueError):
        # ConfigParser's exception text can contain the original secret-bearing line.
        raise OneNETHTTPError("configuration_invalid", "OneNET HTTP 配置无效，请检查独立配置节及数值", 503) from None


def generate_token(access_key: str, user_id: str = "556701") -> str:
    """Same canonical message/HMAC as the verified test_onenet_auto.py; no import."""
    version, method = "2022-05-01", "sha1"
    resource = f"userid/{user_id}"
    expires = str(int(time.time()) + 3600)
    try:
        key = base64.b64decode(access_key.strip(), validate=True)
        if not key:
            raise ValueError
    except (ValueError, UnicodeError):
        raise OneNETHTTPError("configuration_invalid", "用户 AccessKey 必须是有效且非空的 Base64 密钥", 503) from None
    message = f"{expires}\n{method}\n{resource}\n{version}"
    signature = base64.b64encode(hmac.new(key, message.encode("utf-8"), digestmod=method).digest()).decode("ascii")
    return (f"version={version}&res={quote(resource, safe='')}&et={expires}"
            f"&method={method}&sign={quote(signature, safe='')}")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # urllib otherwise forwards the Authorization header to redirect targets.
        return None


def query_properties(config: HTTPConfig) -> dict:
    """Exactly one HTTPS GET of stored cloud properties; no device command API."""
    token = generate_token(config.user_access_key, config.user_id)
    url = QUERY_URL + "?" + urlencode({"product_id": config.product_id, "device_name": config.device_name})
    request = Request(url, method="GET", headers={"Accept": "application/json", "Authorization": token})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=config.timeout_seconds) as response:
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise OneNETHTTPError("invalid_response", "OneNET 返回的数据过大")
        payload = json.loads(raw.decode("utf-8"))
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if status in (401, 403):
            raise OneNETHTTPError("authentication_failed", "OneNET 鉴权失败，请检查用户 AccessKey、用户 ID、权限及系统时间") from None
        raise OneNETHTTPError("upstream_http_error", "OneNET HTTP 查询失败，请检查平台服务或请求限制") from None
    except TimeoutError:
        raise OneNETHTTPError("network_timeout", "OneNET 查询超时，请稍后重试", 504) from None
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise OneNETHTTPError("network_timeout", "OneNET 查询超时，请稍后重试", 504) from None
        raise OneNETHTTPError("network_error", "无法连接 OneNET，请检查网络、代理及 HTTPS 证书") from None
    except (OSError, http.client.HTTPException):
        raise OneNETHTTPError("network_error", "OneNET 网络连接或响应读取失败") from None
    except (ValueError, UnicodeError):
        raise OneNETHTTPError("invalid_response", "OneNET 未返回有效 JSON") from None

    if not isinstance(payload, dict):
        raise OneNETHTTPError("invalid_response", "OneNET 返回的数据结构无效")
    code = payload.get("code")
    if type(code) not in (int, str) or str(code) != "0":
        # Never echo the upstream msg/body: they may include authentication data.
        if str(code) in {"401", "403", "10401", "10403"}:
            raise OneNETHTTPError("authentication_failed", "OneNET 鉴权失败，请检查用户 AccessKey、用户 ID、权限及系统时间")
        raise OneNETHTTPError("upstream_api_error", "OneNET 拒绝查询，请检查用户鉴权、产品 ID、设备名称及访问权限")
    return payload


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError
    number = float(value)
    if not math.isfinite(number):
        raise ValueError
    return number


def _boolean(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        value = value.strip().lower()
        if value in ("true", "1"):
            return True
        if value in ("false", "0"):
            return False
    elif isinstance(value, (int, float)) and value in (0, 1):
        return value == 1
    raise ValueError


def _timestamp(value: object) -> float | None:
    """OneNET time is a millisecond Unix timestamp; also accept seconds."""
    try:
        timestamp = _number(value)
        if timestamp >= 100_000_000_000:
            timestamp /= 1000
        if timestamp <= 0:
            return None
        datetime.fromtimestamp(timestamp, timezone.utc)  # Reject unrepresentable times.
        return timestamp
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def parse_properties(payload: dict, stale_after_seconds: float = 60.0) -> dict:
    data = payload.get("data")
    if isinstance(data, dict):
        data = data.get("list")
    if not isinstance(data, list) or not data:
        raise OneNETHTTPError("data_missing", "OneNET 尚无设备属性数据")
    properties = {}
    for item in data:
        if isinstance(item, dict) and item.get("identifier") in (*CORE_PROPERTIES, "target_humidity"):
            identifier = item["identifier"]
            if identifier in properties:
                raise OneNETHTTPError("invalid_response", "OneNET 返回了重复的设备属性")
            properties[identifier] = item
    if any(name not in properties or properties[name].get("value") is None for name in CORE_PROPERTIES):
        raise OneNETHTTPError("data_missing", "OneNET 缺少温度、空气湿度、土壤 ADC 或水泵状态数据")
    try:
        soil = _number(properties["soil_adc"]["value"])
        if not soil.is_integer():
            raise ValueError
        target = properties.get("target_humidity", {}).get("value")
        if target is None or (isinstance(target, str) and target.strip().lower() in ("", "null")):
            target = None
        else:
            target = _number(target)
        result = {
            "air_temp": _number(properties["air_temp"]["value"]),
            "air_humidity": _number(properties["air_humidity"]["value"]),
            "soil_adc": int(soil),
            "pump_status": _boolean(properties["pump_status"]["value"]),
            "target_humidity": target,
            # Existing UI wording, not a new automatic hardware fault diagnosis.
            "soil_sensor_status": "电容式土壤传感器损坏",
        }
    except (ValueError, TypeError, OverflowError):
        raise OneNETHTTPError("invalid_property", "OneNET 设备属性值为空或类型不合法") from None

    times = [_timestamp(properties[name].get("time")) for name in CORE_PROPERTIES]
    now = time.time()
    # The snapshot is only as fresh as its oldest core property. A static target
    # humidity setting must not make otherwise fresh measurements look stale.
    known_times = [timestamp for timestamp in times if timestamp is not None]
    complete = len(known_times) == len(CORE_PROPERTIES)
    oldest = min(known_times) if complete else None
    result["updated_at"] = (datetime.fromtimestamp(oldest, timezone.utc).isoformat(timespec="milliseconds")
                            if oldest is not None else None)
    result["is_stale"] = (not complete or any(
        now - timestamp > stale_after_seconds or timestamp > now + 5 for timestamp in known_times
    ))
    return result


def get_status() -> dict:
    config = load_config()
    return parse_properties(query_properties(config), config.stale_after_seconds)
