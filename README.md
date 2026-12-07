# 基于 Arduino 的智能灌溉监测与控制系统 V0.6
哈尔滨工业大学 · 智能物联网系统设计与实践 B · 第 7 次课阶段产出

本包为 **V0.6 可复现整理版（2026-12-07）**：以 11 月 23 日保存的 V3 完整源码和 Arduino 固件为基础，按 11 月 30 日及 12 月 7 日的联调记录复原 OneNET HTTP 查询及智能体配置。原网页、MQTT 网关及硬件固件保留。它不是 11 月 30 日本机修改后源码的逐字节副本。未包含真实密钥、生产数据库或云端智能体账户。

## 1. 功能及系统架构

- Arduino UNO R3 + SHT3X + OLED：环境采集、显示、土壤模拟信号读取。
- USB 串口（9600 baud）→ Python 网关 → SQLite 本地记录、OneNET MQTT 属性上报。
- FastAPI / Uvicorn Web V3：监测卡片、历史趋势、事件日志、CSV 导出、多植物会话。DeepSeek 为可选的养护分析服务。
- OneNET HTTP：用户级 AccessKey 自动签名、设备属性只读查询、时效及异常处理。
- 哈工大团队空间智能体：通过 get_current_data HTTP 插件直接查询 OneNET；不访问本机 127.0.0.1。
- 安全边界：固件自动泵禁用，土壤未标定。网页空气湿度低于 30% 仅为软件触发判断，实际设备状态取 pump_status；AI 不控制设备。

```mermaid
flowchart TD
    A[Arduino UNO] -->|USB 9600| B[Python 网关]
    B --> C[SQLite]
    B -->|MQTT| D[OneNET]
    C --> E[本地 FastAPI Web V3]
    D -->|HTTPS 查询| E
    D -->|HTTPS 查询| F[哈工大团队空间智能体]
    E --> G[可选 DeepSeek 分析]
```

原版页面预览（来自 V3 保存包）：

![Web 上位机 V3](preview-desktop.png)
![植物 AI 分析](preview-ai.png)

## 2. 目录

```text
Smart_Irrigation_Upper_Computer_V3/
├── README.md                       # 本复现说明
├── config.example.ini              # 无密钥配置模板
├── requirements.txt                # 运行依赖
├── requirements-test.txt           # 测试附加依赖
├── requirements-validated.txt      # 本次测试直接依赖版本
├── start.bat                       # Windows 真机启动
├── start_offline.bat               # 离线启动，无真实采集
├── firmware/Smart_Irrigation_Final_Test/Smart_Irrigation_Final_Test.ino
├── web_app.py                      # FastAPI、串口、数据库、AI
├── onenet_gateway.py               # MQTT 与串口解析
├── onenet_http.py                  # HTTP 查询
├── generate_token.py               # 智能体临时 Token
├── test_onenet_token.py            # 复核同一 Token
├── dashboard.html / assets/        # 原版 Web 前端
├── tests/test_integration.py        # 离线自动化集成测试
└── docs/                           # 智能体配置、测试记录、原版 README
```

## 3. 环境准备

推荐 Windows 10/11、Python 3.12、Arduino IDE 2.x。真机需要 Arduino UNO、USB 数据线及传感器。OneNET 和 DeepSeek 真实调用需要网络、自己的账户和对应密钥。不要将配置文件上传或共享。

在解压后的项目目录打开 PowerShell：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

如需完全采用本次测试的直接依赖版本，可改为安装 requirements-validated.txt；其中不含完整传递依赖锁定。若未安装 Python 3.12，可先安装该版本再创建虚拟环境。

### 3.1 无硬件离线检查

```powershell
$env:IRRIGATION_OFFLINE = "1"
.\.venv\Scripts\python.exe web_app.py
```

访问 http://127.0.0.1:8000 ，或 http://127.0.0.1:8000/docs 。此模式不连接串口、MQTT、OneNET HTTP 或 DeepSeek，不产生假测量数据。新数据库的监测卡片无实测值属正常现象；数据库会自动建立，可测试植物会话管理。已有数据库会保留历史记录。关闭服务按 Ctrl+C，随后执行：

```powershell
Remove-Item Env:IRRIGATION_OFFLINE -ErrorAction SilentlyContinue
```

也可双击 start_offline.bat（自动优先使用 .venv 中的 Python）。真机模式可双击 start.bat。

### 3.2 自动化集成测试

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-test.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

预期 17 项测试通过。测试通过临时 SQLite、HTTP mock 和 FastAPI TestClient 检查签名、字段转换、缺值和过期、异常响应、解析、网页与本地 API、历史导出及植物会话。不会打开真实 COM 或连接云端。详见 docs/TEST_REPORT.md。

## 4. 真机复现

### 4.1 硬件与固件

| 模块 | Arduino 引脚/接口 |
|---|---|
| SHT3X（SHT31 库） | SDA=A4、SCL=A5；I²C 地址 0x44 |
| OLED SSD1306 | SDA=A4、SCL=A5；I²C 地址 0x3C |
| HW-103 土壤原始信号 | AO=A0，确认供电电压与模块规格 |
| 蜂鸣器 | D8 |
| 继电器信号 | D9（保留自动泵禁用；首次测试断开水泵负载） |

各模块共地并按实际额定电压供电。Arduino IDE 安装 Adafruit GFX Library、Adafruit SSD1306、Adafruit SHT31 Library（及其依赖 Adafruit BusIO）。打开 firmware 目录中的同名 sketch，选择 Arduino Uno 及当前 COM，编译上传。串口监视器设为 9600，验证如下格式（数字为示例）：

```
Temperature: 20.0 C | Humidity: 31.8 % | Soil ADC: 1023 | NOT CALIBRATED | Pump: OFF
```

保留 SOIL_CALIBRATED=false、ENABLE_AUTO_PUMP=false。不得将 ADC=1023 解读为湿度百分比；继电器、水泵供电及缺水保护未完成实物验收。关闭串口监视器后再启动 Python，避免重复占用 COM。

### 4.2 OneNET 控制台

创建物模型产品、设备并保存设备级 Device Key 与用户级 AccessKey（两者不同）。本项目历史环境为 product_id=w565GXswJw、device_name=Arduino_UNO_01、用户 ID=556701；复现者应使用自己的产品、设备与用户 ID。

| 属性标识符 | 类型 | 权限 |
|---|---|---|
| air_temp | double | 只读 |
| air_humidity | double | 只读 |
| soil_adc | int32 | 只读 |
| pump_status | bool | 只读 |
| TargetHumidity | int32 | 读写（可选，本版不下发） |

MQTT 使用原项目已验证的 host=mqtts.heclouds.com、port=1883、设备级 2018-10-31 / SHA256 鉴权，主题为 $sys/{product_id}/{device_name}/thing/property/post。端口 1883 是原实验配置，不保证 TLS 加密；本地部署不开放公网。生产场景应使用平台支持的加密连接。

### 4.3 配置与启动

```powershell
Copy-Item config.example.ini config.ini
notepad config.ini
```

已有 config.ini 时不要覆盖，按模板合并缺少的节。填写 [onenet] 的产品 ID、设备名称及 device_key；[serial] 的实际 COM；[onenet_http] 的 user_id、user_access_key，产品和设备留空可继承 MQTT 配置。可选 [deepseek] 的 api_key、model。环境变量 ONENET_USER_ACCESS_KEY、DEEPSEEK_API_KEY 优先；切勿在前端或提示词填入。

```powershell
Remove-Item Env:IRRIGATION_OFFLINE -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe web_app.py
```

浏览器打开 http://127.0.0.1:8000 。另开 PowerShell 查询（先等待约 10～20 秒使设备更新）：

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/status | ConvertTo-Json -Depth 10
Invoke-RestMethod http://127.0.0.1:8000/api/onenet/status | ConvertTo-Json -Depth 10
```

开启 OneNET 控制台检查最新上报与本地状态是否一致。MQTT 上报回复 code=200，HTTP 业务成功 code=0，不应混淆。历史数据可通过 /api/history?minutes=60 与 /api/export.csv?minutes=1440 检查。`/api/onenet/status` 成功响应示例（非实时实测）：

```json
{
  "code": 0,
  "msg": "success",
  "data": {
    "air_temp": 20.0,
    "air_humidity": 31.8,
    "soil_adc": 1023,
    "pump_status": false,
    "target_humidity": null,
    "soil_sensor_status": "abnormal",
    "updated_at": 1796047278697,
    "is_stale": true
  }
}
```

实际响应另含 property_times（四属性各自上报时间）。updated_at 为可用时间中的最新值，任一监测属性缺失、超时、时间未来异常均标记 is_stale=true，默认阈值 60 秒。查询失败返回非 2xx HTTP 与非零业务码；不把异常写成成功。字符串 false 正确转换为 JSON false；ADC 未标定不计算百分比。

## 5. 智能体复现（团队空间）

完整步骤、输入输出配置、提示词、开场白、审核要求及诊断见 [docs/HIT_AGENT.md](docs/HIT_AGENT.md)。

先生成并验证临时 Token：

```powershell
.\.venv\Scripts\python.exe generate_token.py --user-id 556701
.\.venv\Scripts\python.exe test_onenet_token.py --product-id w565GXswJw --device-name Arduino_UNO_01
```

命令内 ID 是原项目示例，换为自己的值。脚本通过隐藏输入读取密钥或 Token，生成 Token 会显示在终端供本人复制；不得录屏泄露凭证。签名按 2022-05-01、userid/用户ID、HMAC-SHA1 格式，默认 24 小时。插件 Debug 和智能体运行时授权须分别核对。测试通过后才提交审核。

## 6. 验收与故障定位

| 现象 | 检查 |
|---|---|
| 串口读不到 / Access denied | 设备管理器确认 COM；关闭 IDE 监视器和独立网关 |
| MQTT 未连接 | 核对设备 ID、设备级 Device Key、网络与系统时间 |
| HTTP 10403 | 验证同一 Token；用户级 AccessKey，不能用设备级 key |
| Debug 成功、智能体 0 Tokens | 展开调用记录判断是否实际调用工具；暂时解绑问答库以排除直接命中静态答案 |
| 返回旧值 | 查看 property_times 和 is_stale；检查 Arduino 是否持续上传 |
| 土壤 ADC=1023 | 信号达到上限，结合已知异常排查硬件；不据此开泵 |
| AI 无法分析 | 检查可选 DeepSeek API key、账号支持的 model 与网络 |
| 本机无法访问 | 检查服务终端、端口 8000 占用；不要改成公网监听 |

当前状态：原 V0.6 的真实 OneNET 与本机查询曾通过，用户反馈 9 组测试通过；本整理包另外通过 17 项离线自动化测试。12 月 7 日团队空间插件 Debug 返回属性数据，但智能体端到端问答仍出现 0 Tokens 固定答案，待复测；审核尚未证实通过。土壤标定、水泵实物联调、缺水保护及真实 DeepSeek 独立调用未在本包验证。

## 7. 安全与提交

压缩包不含 config.ini、真实密钥、SQLite 实测数据库、缓存、日志或虚拟环境。重新启动会建立本地数据库。正式演示前重新生成 Token 并检查数据新鲜性；提交给教师时只交脱敏模板、源码、测试报告和可复现配置说明。云端智能体需在授权团队空间自行创建；本地包不会自动发布云端资产。

原项目仓库：https://github.com/5risingupup-hue/Smart-Irrigation-System （本包未向仓库推送任何修改）。
