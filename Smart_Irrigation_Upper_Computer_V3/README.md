# 智能灌溉上位机 V3.0

基于既有 V2，沿用 Arduino UNO → USB COM9 → Python → OneNET MQTT → SQLite 的数据通路，在不更改 Arduino 程序的前提下优化监控界面，并增加 DeepSeek 植物分析模块。

## V3 改动

1. 首页绿色横幅的 PPT 花盆原型图在横幅内部垂直居中，响应式适配。
2. 环境温度卡片增加随温度变化的渐变进度条，参考刻度 -10～45°C（不是植物适温诊断）；空气湿度条保留。
3. “水泵软件状态”直接显示“开启 / 关闭 / 待机”；取消页面中“模拟”“软件模拟模式”“实际继电器不受本页面控制”等文案。触发条件仍为**空气湿度 < 30%**。页面不具备驱动真实水泵的能力；设备原始泵状态仍保留在“设备与云平台”的“水泵设备上报”中，OneNET 不会收到由页面虚构的泵状态。
4. 左侧新增“植物 AI 分析”：可新建多株植物的独立会话（名称、品种、位置、备注），切换、重命名、删除、保存聊天记录；本地 SQLite 持久化。后端使用 DeepSeek API，自动为每次对话附上近期 Arduino 环境数据。
5. 保留原来的温湿度、土壤原始值、历史曲线、CSV、运行日志及 OneNET 云端数据上报。

## 一、安装

推荐把压缩包放在 `C:\Users\21550\Desktop\IOT\` 目录下解压，得到：

`C:\Users\21550\Desktop\IOT\Smart_Irrigation_Upper_Computer_V3\`

在 V3 文件夹中打开 PowerShell，先停止正在运行的 V2（在旧 PowerShell 中按 Ctrl+C），同时关闭 Arduino IDE 串口监视器。COM9 只能由一个程序使用。

复用旧的 OneNET 配置：

```powershell
Copy-Item ..\Smart_Irrigation_Upper_Computer_V2\config.ini .\config.ini
```

如果 V2 目录没有配置，则可从 `..\OneNET_Arduino_USB_Gateway\config.ini` 复制；也可复制 `config.example.ini` 后重新填写设备参数。

安装依赖并启动：

```powershell
py -m pip install -r requirements.txt
py web_app.py
```

浏览器打开：`http://127.0.0.1:8000`。如果仍显示旧页面，使用 Ctrl+F5 强制刷新。

### 保留旧版 SQLite 历史

可选：在 V2、V3 都停止的情况下，从 V2 复制 `irrigation_data.sqlite3` 到 V3 的同名位置；V3 启动时会**自动创建 AI 会话数据表**，不会删除旧采样记录。如果有 SQLite WAL 活跃事务，请在两版服务完全退出后再复制。

## 二、接入 DeepSeek API

1. 前往 https://platform.deepseek.com/ 创建或取得自己的 API Key。
2. 在 V3 的 `config.ini` 文件末尾追加（如果已有 `[deepseek]` 则只修改该段）：

```ini
[deepseek]
api_key = 这里填写你自己的DeepSeek_API_Key
model = deepseek-flash
```

3. 保存、重启 `py web_app.py`。打开左侧“植物 AI 分析”，页面上方应显示 `DeepSeek 已配置 · deepseek-flash`。
4. 点击“我的植物”右侧 `+`，为不同植物建立独立会话并对话。输入框支持 Enter 发送、Shift+Enter 换行。后端会在每次调用中附带当前环境数据和植物档案。

**密钥安全：** 不要把 `config.ini` 传给他人、放到前端 JS、上传 GitHub；项目 `.gitignore` 已排除它。项目仅监听本机 `127.0.0.1`。DeepSeek API 请求会将所选植物档案、对话内容和当前共享传感器数据发送到 DeepSeek 服务端，请避免填写不必要的个人隐私。API 使用和计费以 DeepSeek 平台为准。

也可以改用环境变量 `DEEPSEEK_API_KEY` 与 `DEEPSEEK_MODEL`，环境变量优先于配置文件。模型使用当前官方支持的 `deepseek-flash`，接口是 `POST https://api.deepseek.com/chat/completions`，可改为 `deepseek-v4-pro`（费用和响应时间可能更高）。

没有配置 API Key 时，其他监控功能仍可正常使用；会话可以新建，但 AI 发送会被禁用且明确提示配置密钥。程序不会生成假的 AI 结果。

## 三、当前环境数据的含义

所有植物会话**共享同一个 Arduino 监测站**。如果某株植物摆放在不同房间、不同阳台，传感器数据可能不能代表它的真实环境；AI 会提醒注意。

- `air_temp` / `air_humidity` 是 SHT3X 的测量值。
- `soil_adc = 1023` 仍是未经校准且可能异常的原始值，不是“土壤湿度 100%”；页面“电容式土壤传感器损坏”为指定展示文案，并非自动硬件故障诊断。
- 仅靠环境温湿度无法直接判断植株是否健康或确定病害；应补充植物品种、光照和叶片观察信息。

## 四、接口与工程限制

原有只读 API 不变：

- `GET /api/status`
- `GET /api/history?minutes=60`
- `GET /api/events`
- `GET /api/export.csv?minutes=1440`

新增 AI API：

- `GET /api/ai/status`：是否配置 DeepSeek 与当前模型（不会返回 Key）
- `GET /api/ai/conversations`：植物会话列表
- `POST /api/ai/conversations`：新建植物会话
- `GET /api/ai/conversations/{id}`：会话与消息
- `PATCH /api/ai/conversations/{id}`：重命名
- `DELETE /api/ai/conversations/{id}`：删除
- `POST /api/ai/conversations/{id}/messages`：向 DeepSeek 发送消息并保存回复

本版本**不发送继电器控制命令**。空气湿度阈值切换仅针对网页内的“水泵软件状态”，Arduino 的 `pump_status` 独立上报 OneNET。要控制真实水泵，需另做硬件/串口下行联调，验证独立供电、继电器触发电平、续流二极管、干运行/缺水保护与运行超时等。

## 五、验证说明

已进行 Python 语法、前端 JS 语法、SQLite 多会话 CRUD、Mock DeepSeek 回复、页面桌面端静态预览的本地测试；未使用你的真实 DeepSeek API Key，实际请求与电脑硬件/OneNET 联动需要在你自己的电脑上验证。

官方 DeepSeek 文档：
- https://api-docs.deepseek.com/zh-cn/guides/build_a_chatbot/
- https://api-docs.deepseek.com/zh-cn/guides/multi_round_chat/
