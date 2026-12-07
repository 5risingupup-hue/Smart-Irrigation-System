import requests
from getpass import getpass

url = "https://iot-api.heclouds.com/thingmodel/query-device-property"

token = getpass("请输入官方 API 调试返回的 authorization: ").strip()

headers = {
    "Accept": "application/json",
    "authorization": token
}

params = {
    "product_id": "w565GXswJw",
    "device_name": "Arduino_UNO_01"
}

response = requests.get(
    url,
    headers=headers,
    params=params,
    timeout=15
)

print("HTTP Status:", response.status_code)
print("OneNET Response:", response.text)
