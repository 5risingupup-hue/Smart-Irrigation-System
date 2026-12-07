import requests
import base64
import hmac
import time
from urllib.parse import quote
from getpass import getpass

USER_ID = "556701"
PRODUCT_ID = "w565GXswJw"
DEVICE_NAME = "Arduino_UNO_01"

URL = "https://iot-api.heclouds.com/thingmodel/query-device-property"


def generate_token(access_key):
    version = "2022-05-01"
    res = f"userid/{USER_ID}"
    et = str(int(time.time()) + 3600)
    method = "sha1"

    key = base64.b64decode(access_key.strip(), validate=True)
    message = f"{et}\n{method}\n{res}\n{version}"

    signature = hmac.new(
        key,
        message.encode("utf-8"),
        digestmod=method
    ).digest()

    sign = base64.b64encode(signature).decode()

    return (
        f"version={version}"
        f"&res={quote(res, safe='')}"
        f"&et={et}"
        f"&method={method}"
        f"&sign={quote(sign, safe='')}"
    )


access_key = getpass("请输入 OneNET 用户 AccessKey: ")
token = generate_token(access_key)

response = requests.get(
    URL,
    headers={
        "Accept": "application/json",
        "authorization": token
    },
    params={
        "product_id": PRODUCT_ID,
        "device_name": DEVICE_NAME
    },
    timeout=15
)

print("HTTP Status:", response.status_code)

result = response.json()

print("OneNET code:", result.get("code"))
print("OneNET msg:", result.get("msg"))

if result.get("code") == 0:
    print("\n鉴权成功，设备数据如下：\n")

    for item in result.get("data", []):
        name = item.get("name")
        value = item.get("value", "暂无数据")
        print(f"{name}: {value}")
else:
    print("鉴权失败，请检查用户 AccessKey")