
import time
import hmac
import hashlib
import base64
import json
from getpass import getpass
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

user_id = input("OneNET 用户ID: ").strip()
access_key = getpass("用户 AccessKey: ").strip()

version = "2022-05-01"
res = f"userid/{user_id}"
et = str(int(time.time()) + 3600)
method = "sha1"

message = f"{et}\n{method}\n{res}\n{version}"

signature = base64.b64encode(
    hmac.new(
        base64.b64decode(access_key),
        message.encode(),
        hashlib.sha1
    ).digest()
).decode()

token = (
    f"version={version}"
    f"&res={quote(res, safe='')}"
    f"&et={et}"
    f"&method={method}"
    f"&sign={quote(signature, safe='')}"
)

url = (
    "https://iot-api.heclouds.com/"
    "thingmodel/query-device-property?"
    + urlencode({
        "product_id": "w565GXswJw",
        "device_name": "Arduino_UNO_01"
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

with urlopen(request, timeout=15) as response:
    result = json.load(response)

print(json.dumps(result, ensure_ascii=False, indent=2))

if result.get("code") == 0:
    print("\n鉴权成功。以下Token仅在本地使用，不要分享：")
    print(token)
