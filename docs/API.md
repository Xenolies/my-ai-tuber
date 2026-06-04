# HTTP API 文档

FastAPI 应用入口：`src/api/__init__.py`（`app`）

启动：

```bash
uvicorn src.api:app --reload --host 127.0.0.1 --port 8000
```

启动时（lifespan）会自动：

1. 读取 `config/config.yaml` → 装配所有插件（LLM / ASR / TTS / Filter / VTS / Danmaku / Memory / Monologue）
2. 读取 `config/persona_config.yaml` → 构建 system prompt 注入 LLM + allowed_tags 注入 Filter
3. 构造 LiveSession 单例并可选启动自言自语

交互式文档：`http://localhost:8000/docs`

---

## 通用约定

- 所有请求体使用 `application/json`（文件上传除外）
- 错误格式：FastAPI 默认，`{"detail": "..."}`，HTTP 状态码 4xx/5xx
- 路由会**按 kind 动态选择已装配的插件**（取该 kind 下第一个），不写死具体实现名
- CORS 已默认开启全开放（`allow_origins=["*"]`）+ `X-Emotions` 头暴露

---

## 1. 对话接口 `/chat`

### 1.1 `POST /chat` — 一次性对话

**请求体**

| 字段      | 类型              | 必填 | 说明     |
|-----------|-------------------|------|----------|
| `message` | str               | 是   | 用户输入 |
| `history` | list[HistoryTurn] | 否   | 多轮对话历史 |

```json
{ "message": "你好，今天天气怎么样？" }
```

**响应**（`application/json`）

| 字段         | 类型              | 说明                        |
|--------------|-------------------|-----------------------------|
| `reply`      | str               | LLM 回复原文（含 `[tag]`）  |
| `clean_text` | str               | 去标签后的纯文本            |
| `emotions`   | list[EmotionMark] | 情绪标签序列 `{tag, offset}` |

```json
{
  "reply": "[开心]今天天气真好呀，要不要出去走走？",
  "clean_text": "今天天气真好呀，要不要出去走走？",
  "emotions": [{"tag": "开心", "offset": 0}]
}
```

**curl 示例**

```bash
curl -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"你好"}'
```

---

### 1.2 `POST /chat/stream` — SSE 流式对话

服务端实时推送 LLM 增量文本和情绪标签，结束时附完整文本。

**请求体**：同 `/chat`。

**响应**：`text/event-stream`，事件体为 JSON。

事件类型：

| 形态 | 含义 |
|------|------|
| `data: {"type":"emotion", "tag":"开心"}` | 检测到情绪标签 |
| `data: {"type":"text", "delta":"片段"}` | 一段增量文本 |
| `data: {"type":"done", "reply":"原文", "clean_text":"...", "emotions":[...]}` | 流结束信号 |
| `data: {"type":"error", "message":"..."}` | 出错 |

**curl 示例**

```bash
curl -N -X POST http://localhost:8000/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"message":"讲个笑话"}'
```

**前端示例（fetch + ReadableStream）**

```js
const resp = await fetch('/chat/stream', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ message: '讲个笑话' }),
});
const reader = resp.body.getReader();
const decoder = new TextDecoder();
let buffer = '';
while (true) {
  const { done, value } = await reader.read();
  if (done) break;
  buffer += decoder.decode(value, { stream: true });
  let idx;
  while ((idx = buffer.indexOf('\n\n')) !== -1) {
    const event = buffer.slice(0, idx);
    buffer = buffer.slice(idx + 2);
    if (!event.startsWith('data:')) continue;
    const payload = JSON.parse(event.slice(5).trim());
    // 处理 payload.type
  }
}
```

> 说明：由于本接口是 `POST + body`，浏览器原生 `EventSource` 无法直接使用，需用 `fetch + ReadableStream` 解析。

---

### 1.3 `POST /chat/stream-tts` — SSE 流式对话 + 实时 TTS

在 `/chat/stream` 的基础上，按句边界实时触发 TTS 合成，音频以 base64 随 SSE 返回。前端可以边收文本边播放语音，降低首音延迟。

**请求体**：同 `/chat`。

**响应**：`text/event-stream`，事件体为 JSON（`/chat/stream` 的超集）。

新增事件类型：

| 形态 | 含义 |
|------|------|
| `data: {"type":"audio", "data":"<base64_wav>", "text":"句子内容"}` | 一句合成好的音频 |

完整事件类型：`emotion` / `text` / `audio` / `done` / `error`。

---

## 2. 语音接口

### 2.1 `POST /tts` — 文本转语音

**请求体**

| 字段          | 类型 | 必填 | 默认                          | 说明                          |
|---------------|------|------|-------------------------------|-------------------------------|
| `text`        | str  | 是   | —                             | 要合成的文本                  |
| `voice`       | str  | 否   | 配置中的 voice (默认晓晓)     | edge-tts 发音人               |
| `rate`        | str  | 否   | `+0%`                         | 语速调整                      |
| `volume`      | str  | 否   | `+0%`                         | 音量调整                      |
| `apply_filter`| bool | 否   | `true`                        | 是否先走 Filter 剥离 `[tag]`  |

```json
{ "text": "你好，我是铃可。", "voice": "zh-CN-XiaoxiaoNeural" }
```

**响应**：`audio/mpeg`（mp3 字节流）

响应头：
- `Content-Disposition: inline; filename="tts.mp3"`
- `X-Emotions`: percent-encoded JSON 情绪标签数组

**curl 示例**

```bash
curl -X POST http://localhost:8000/tts \
  -H "Content-Type: application/json" \
  -d '{"text":"你好"}' \
  --output reply.mp3
```

### 2.2 `POST /pipeline` — 完整语音对话（ASR → LLM → Filter → TTS）

**请求**：`multipart/form-data`

| 字段   | 类型 | 必填 | 说明           |
|--------|------|------|----------------|
| `file` | file | 是   | 输入音频文件   |

**响应**：`audio/mpeg`（mp3 字节流），响应头同 `/tts`。

每步独立 try/except，失败时返回明确的步骤级错误信息（如 `"ASR 失败: ..."`）。

**curl 示例**

```bash
curl -X POST http://localhost:8000/pipeline \
  -F "file=@input.wav" \
  --output reply.mp3
```

---

## 3. 插件管理 `/plugins`

### `GET /plugins`

返回已注册插件名列表。

**响应**

```json
{ "plugins": ["llm.deepseek", "asr.whisper", "tts.edge", "filter.emotion", "vts.default", "danmaku.bilibili", "memory.milvus", "monologue.default"] }
```

---

## 4. 配置管理 `/config`

读写各类配置文件。写入后可通过 `POST /config/reload` 热重载使配置生效，无需重启服务。

### 4.1 LLM 配置

**`GET /config/llm`**

获取当前 LLM 配置（来自 `config.yaml` 的 `Plugin.llm.params`）。

| 字段       | 类型 | 默认                          |
|------------|------|-------------------------------|
| `api_base` | str  | `"https://api.deepseek.com"`  |
| `api_key`  | str  | `""`                          |
| `model`    | str  | `"deepseek-v4-pro"`           |

**`PUT /config/llm`** — 整体替换 LLM 配置。

### 4.2 人设配置

**`GET /config/persona`**

获取当前人格配置（来自 `persona_config.yaml`）。

| 字段                | 类型   | 说明                                        |
|---------------------|--------|---------------------------------------------|
| `identity`          | object | `name / age / occupation / background / personality_type` |
| `language_style`    | object | 语言风格相关字段                            |
| `output_format`     | object | 输出格式约束、情绪标签、正反例              |
| `behavior_patterns` | object | 应答策略、互动风格、情绪反应                |
| `knowledge_domains` | object | 知识范围、边界                              |

**`PUT /config/persona`** — 整体替换人格配置。请求体为完整 persona dict。

### 4.3 弹幕配置

**`GET /config/danmaku`**

| 字段         | 类型   | 说明                        |
|--------------|--------|-----------------------------|
| `room_id`    | int    | B 站直播间房间号（长号）    |
| `sessdata`   | str    | B 站 SESSDATA cookie        |
| `admin_uids` | list[int] | 管理员 UID 列表          |

**`PUT /config/danmaku`** — 整体替换弹幕配置。

### 4.4 直播配置

**`GET /config/live`**

| 字段                  | 类型           | 说明                               |
|-----------------------|----------------|------------------------------------|
| `audio_output_device` | str\|int\|null | 音频输出设备名/索引（留空=默认）   |

**`PUT /config/live`** — 整体替换直播配置。

### 4.5 自言自语配置

**`GET /config/monologue`**

| 字段            | 类型  | 默认  | 说明                     |
|-----------------|-------|-------|--------------------------|
| `enabled`       | bool  | false | 启动时是否自动开启       |
| `idle_seconds`  | float | 30.0  | 无输入多久后触发（秒）   |
| `jitter_seconds`| float | 10.0  | 随机抖动幅度（秒）       |
| `history_size`  | int   | 3     | 用于生成 monologue 的历史轮次 |

**`PUT /config/monologue`** — 整体替换自言自语配置。

### 4.6 长期记忆配置

**`GET /config/memory`**

| 字段                      | 类型  | 默认 | 说明                                    |
|---------------------------|-------|------|-----------------------------------------|
| `enabled`                 | bool  | false| 总开关                                  |
| `history_turns`           | int   | 6    | 短期记忆窗口轮次                        |
| `recall_top_k`            | int   | 5    | 召回条数                                |
| `recall_threshold`        | float | 0.6  | 相似度阈值                              |
| `recall_max_chars`        | int   | 600  | 召回文本最大拼接字符数                  |
| `recall_refresh_on_turn`  | bool  | true | 每轮对话后是否异步刷新召回缓存          |
| `auto_pick_enabled`       | bool  | false| LLM 后处理自动判断写入（开销大）        |

**`PUT /config/memory`** — 整体替换长期记忆配置。

### 4.7 ASR 配置

**`GET /config/asr`**

| 字段     | 类型                 | 说明                          |
|----------|----------------------|-------------------------------|
| `impl`   | `"mock"\|"whisper"`  | 实现选择                      |
| `params` | WhisperParams\|null  | whisper 参数（mock 时为 null） |

`WhisperParams` 字段：`model_size` / `device` / `compute_type` / `language` / `input_device` / `vad_aggressiveness` / `silence_ms` / `min_speech_ms` / `model_repo` / `model_path` / `cache_dir`。

**`PUT /config/asr`** — 切换 ASR 实现（mock ↔ whisper）并更新参数。

### 4.8 热重载

**`POST /config/reload`**

重读 `config.yaml` + `persona_config.yaml`，重建 PluginManager 和 LiveSession。正在排队的输入会丢失，重载完成后 live session 需手动重新 start。

```bash
curl -X POST http://localhost:8000/config/reload
```

**响应**

```json
{ "ok": true, "plugins": ["..."], "monologue_running": false }
```

---

## 5. 直播管理 `/live`

### 5.1 `POST /live/start` — 启动直播

```json
{ "source": "danmaku" }
```

`source` 可选 `"asr"` | `"danmaku"` | `null`（不指定则只启 worker 不连输入源）。

### 5.2 `POST /live/stop` — 停止直播

停止所有输入源 + worker 线程。

### 5.3 `POST /live/inject` — 管理员注入文本

```json
{ "text": "你好铃可", "user": "管理员" }
```

走完整 live 流水线（LLM→Filter→VTS→TTS→播放）。不要求 live session 已启动。

### 5.4 `GET /live/status` — 直播状态

```json
{
  "running": true,
  "monologue_running": false,
  "monologue_available": true,
  "queue_size": 0,
  ...
}
```

---

## 6. 长期记忆 `/memory`

运行期长期记忆的写入与召回由 LiveSession 内部 hook 完成，以下接口用于管理后台调试和手动维护。

### 6.1 `GET /memory/recent?limit=20`

按时间倒序列出最近 N 条记忆。

```json
[
  { "id": "xxx", "content": "...", "kind": "turn", "ts": 1717500000, "source_user": "观众A", "score": null }
]
```

### 6.2 `POST /memory/search` — 向量相似度检索

```json
{ "query": "铃可喜欢什么", "top_k": 5, "threshold": 0.6 }
```

### 6.3 `POST /memory/store` — 手动写入记忆

```json
{ "content": "铃可最喜欢吃草莓蛋糕", "kind": "manual", "user": "管理员" }
```

### 6.4 `POST /memory/clear` — 清除记忆

```json
{ "kind": null }
```

`kind=null` 全清，指定 kind 只清那一类。

### 6.5 `PUT /memory/{id}` — 编辑记忆文本

```json
{ "content": "修正后的内容" }
```

### 6.6 `DELETE /memory/{id}` — 删除单条记忆

---

## 7. 自言自语 `/monologue`

与 `/live/start` / `/live/stop` 完全解耦，可独立控制。

### 7.1 `POST /monologue` — 生成一句（单次调用）

```json
{ "history": [...], "with_audio": true }
```

**响应**

```json
{
  "raw": "[开心]今天天气真好呀",
  "clean_text": "今天天气真好呀",
  "emotions": [{"tag": "开心", "offset": 0}],
  "audio_base64": "..."
}
```

### 7.2 `POST /monologue/start` — 启动后台守望线程

```json
{ "idle_seconds": 30, "jitter_seconds": 10, "history_size": 3 }
```

全部可选，不传使用配置默认值。

### 7.3 `POST /monologue/stop` — 停止后台守望线程

### 7.4 `GET /monologue/status` — 状态查询

```json
{ "running": false, "available": true }
```

---

## 8. VTube Studio `/vts`

### 8.1 `GET /vts/hotkeys` — 列出可用 hotkey

从 VTS 当前模型获取所有绑定快捷键的 ID 和名称，供用户填到 `vts_expression_map.yaml`。

### 8.2 `GET /vts/stream` — SSE 面部参数流（调试用）

约 20fps 推送 VTS 面部追踪参数。仅作调试工具保留。

---

## 9. 音频设备 `/devices`

### `GET /devices/audio`

枚举本地音频输入（麦克风）和输出（音响）设备列表。

```json
{
  "inputs":  [{ "index": 1, "name": "...", "channels": 2, "is_default": true, ... }],
  "outputs": [{ "index": 3, "name": "...", "channels": 2, "is_default": true, ... }]
}
```

Windows 下只保留 WASAPI hostapi 的设备，避免同一物理设备重复出现。

---

## 10. 错误处理

| 场景                                | 状态码 | 响应体                                  |
|-------------------------------------|--------|-----------------------------------------|
| 配置中未装配某个 kind 的插件        | 500    | `{"detail": "未注册 {kind} 插件"}`      |
| PluginManager 未初始化              | 500    | `RuntimeError: PluginManager 未初始化`  |
| LiveSession 未初始化                | 500    | `RuntimeError: LiveSession 未初始化`    |
| LLM/TTS 上游异常（如鉴权/网络）     | 500    | 由 httpx/edge-tts 抛出的异常被透传      |
| 请求体校验失败                      | 422    | FastAPI 默认的字段级错误                |
| /live/start 重复启动               | 400    | `{"detail": "直播已在运行中"}`          |
| /monologue/start 插件未装配        | 400    | `{"detail": "monologue 插件未注册"}`    |

---

## 11. 消息协议（接口背后）

API 路由内部统一通过 `PluginManager.dispatch(Message)` 调用插件：

| API 路由 | 内部消息序列 |
|----------|-------------|
| `POST /chat` | `llm.chat` → `llm.reply` → `filter.process` → `filter.result` |
| `POST /chat/stream` | `llm.chat.stream` (on_delta → EmotionStreamer) → `llm.reply` → `filter.process` |
| `POST /chat/stream-tts` | `llm.chat.stream` (on_delta → EmotionStreamer + 句切分 TTS) → `llm.reply` → `filter.process` |
| `POST /tts` | 可选 `filter.process` → `tts.synthesize` → `tts.audio` |
| `POST /pipeline` | `asr.transcribe` → `asr.text` → `llm.chat` → `llm.reply` → `filter.process` → `tts.synthesize` → `tts.audio` |
| `POST /live/inject` | LiveSession 内部 `llm.chat` → `filter.process` → `vts.*` → `tts.synthesize` → 播放 |

参见 [`PROJECT.md`](./PROJECT.md) 的「消息类型约定」「数据流」章节。

---

## 12. 端口与跨域

- 默认监听 `127.0.0.1:8000`，可由 `uvicorn` 参数调整
- **CORS 已默认开启**：`allow_origins=["*"]`，`expose_headers=["X-Emotions"]`。如需要更严格策略，修改 `src/api/__init__.py` 中的 `CORSMiddleware` 配置
- `X-Emotions` 响应头为 percent-encoded JSON（HTTP 头只允许 latin-1），前端读出来需 `decodeURIComponent` 再 `JSON.parse`
