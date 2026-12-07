import base64
import hmac
import time
from urllib.parse import quote
from getpass import getpass

USER_ID = "556701"
VERSION = "2022-05-01"
METHOD = "sha1"

access_key = getpass("请输入 OneNET 用户 AccessKey: ").strip()

res = f"userid/{USER_ID}"

# 有效期为24小时
et = str(int(time.time()) + 7 * 86400)

key = base64.b64decode(access_key, validate=True)

string_to_sign = f"{et}\n{METHOD}\n{res}\n{VERSION}"

signature = hmac.new(
    key,
    string_to_sign.encode("utf-8"),
    digestmod=METHOD
).digest()

sign = base64.b64encode(signature).decode()

token = (
    f"version={VERSION}"
    f"&res={quote(res, safe='')}"
    f"&et={et}"
    f"&method={METHOD}"
    f"&sign={quote(sign, safe='')}"
)

print("\n生成的 OneNET Token：\n")
print(token)