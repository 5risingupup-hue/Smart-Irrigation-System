
import base64
import hashlib
import hmac
import json
import time
from getpass import getpass
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

PRODUCT_ID = "w565GXswJw"
DEVICE_NAME = "Arduino_UNO_01"

access_key = getpass("请输入 OneNET 产品 AccessKey: ").strip()

version = "2022-05-01"
res = f"products/{PRODUCT_ID}"
et = str(int(time.time()) + 3600)
method = "sha1"

message = f"{et}\n{method}\n{res}\n{version}"

signature = base64.b64encode(
    hmac.new(
        base64.b64decode(access_key, validate=True),
        message.encode("utf-8"),
        hashlib.sha1
    ).digest()
).decode("utf-8")

token = (
    f"version={version}"
    f"&res={quote(res, safe='')}"
    f"&et={et}"
    f"&method={method}"
    f"&sign={quote(signature, safe='')}"
)

url = (
    "https://iot-api.heclouds.com/thingmodel/query-device-property?"
    + urlencode({
        "product_id": PRODUCT_ID,
        "device_name": DEVICE_NAME
    })
)

request = Request(
    url,
    headers={
        "authorization": token,
        "Accept": "application/json"
    },
    method="GET"
)

try:
    with urlopen(request, timeout=15) as response:
        result = json.load(response)
except HTTPError as e:
    print("HTTP 状态码:", e.code)
    print(e.read().decode("utf-8", errors="replace"))
    raise SystemExit(1)

print("OneNET code:", result.get("code"))
print("OneNET msg:", result.get("msg"))

if result.get("code") == 0:
    print("鉴权与查询成功")
    print(json.dumps(result.get("data"), ensure_ascii=False, indent=2))
else:
    print("接口仍未通过鉴权或查询")
