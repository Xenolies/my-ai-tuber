# HTTP API 文档

FastAPI 应用入口：`src/api/__init__.py`（`app`）

启动：

```bash
uvicorn src.api:app --reload --host 127.0.0.1 --port 8000
```

启动时（lifespan）会自动：

1. 读取 `config/config.yaml` → 装配 LLM / ASR / TTS 插件
2. 读取 `config/persona_config.yaml` → 构建 system prompt 注入 LLM

交互式文档：`http://localhost:8000/docs`

---

## 通用约定

- 所有请求体使用 `application/json`（文件上传除外）
- 错误格式：FastAPI 默认，`{"detail": "..."}`，HTTP 状态码 4xx/5xx
- 路由会**按 kind 动态选择已装配的插件**（取该 kind 下第一个），不写死具体实现名

---

## 1. 对话接口 `/chat`

### 1.1 `POST /chat` — 一次性对话

**请求体**

| 字段      | 类型 | 必填 | 说明     |
|-----------|------|------|----------|
| `message` | str  | 是   | 用户输入 |

```json
{ "message": "你好，今天天气怎么样？" }
```

**响应**（`application/json`）

| 字段    | 类型 | 说明        |
|---------|------|-------------|
| `reply` | str  | LLM 回复文本 |

```json
{ "reply": "[开心]今天天气真好呀，要不要出去走走？" }
```

**curl 示例**

```bash
curl -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"你好"}'
```

---

### 1.2 `POST /chat/stream` — SSE 流式对话

服务端逐字推送 LLM 增量，结束时附完整文本。

**请求体**：同 `/chat`。

**响应**：`text/event-stream`，事件体为 JSON，按 SSE 规范以 `data:` 前缀逐行发送，事件之间 `\n\n` 分隔。

事件类型：

| 形态                                | 含义           |
|-------------------------------------|----------------|
| `data: {"delta": "片段"}`           | 一段增量文本   |
| `data: {"done": true, "reply": "完整文本"}` | 流结束信号     |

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
let full = '';
while (true) {
  const { done, value } = await reader.read();
  if (done) break;
  buffer += decoder.decode(value, { stream: true });
  // SSE 事件以 \n\n 分隔
  let idx;
  while ((idx = buffer.indexOf('\n\n')) !== -1) {
    const event = buffer.slice(0, idx);
    buffer = buffer.slice(idx + 2);
    if (!event.startsWith('data:')) continue;
    const payload = JSON.parse(event.slice(5).trim());
    if (payload.delta) {
      full += payload.delta;
      // 渲染逐字效果
    } else if (payload.done) {
      console.log('完整回复:', payload.reply);
    }
  }
}
```

> 说明：由于本接口是 `POST + body`，浏览器原生 `EventSource` 无法直接使用，需用 `fetch + ReadableStream` 解析。

---

## 2. 语音接口

### 2.1 `POST /tts` — 文本转语音

**请求体**

| 字段     | 类型 | 必填 | 默认                          | 说明                          |
|----------|------|------|-------------------------------|-------------------------------|
| `text`   | str  | 是   | —                             | 要合成的文本                  |
| `voice`  | str  | 否   | 配置中的 voice (默认晓晓)     | edge-tts 发音人，如 `zh-CN-XiaoxiaoNeural` |
| `rate`   | str  | 否   | `+0%`                         | 语速调整                      |
| `volume` | str  | 否   | `+0%`                         | 音量调整                      |

```json
{ "text": "你好，我是铃可。", "voice": "zh-CN-XiaoxiaoNeural" }
```

**响应**：`audio/mpeg`（mp3 字节流）

响应头 `Content-Disposition: inline; filename="tts.mp3"`。

**curl 示例**

```bash
curl -X POST http://localhost:8000/tts \
  -H "Content-Type: application/json" \
  -d '{"text":"你好"}' \
  --output reply.mp3
```

**前端示例**

```js
const blob = await fetch('/tts', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ text: '你好' }),
}).then(r => r.blob());

const audio = new Audio(URL.createObjectURL(blob));
audio.play();
```

---

### 2.2 `POST /pipeline` — 完整语音对话（ASR → LLM → TTS）

**请求**：`multipart/form-data`

| 字段   | 类型 | 必填 | 说明           |
|--------|------|------|----------------|
| `file` | file | 是   | 输入音频文件   |

**响应**：`audio/mpeg`（mp3 字节流），响应头同 `/tts`。

> 当前 ASR 是 mock 实现（返回固定占位文本），上传任意文件均可走通流程。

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
{ "plugins": ["llm.deepseek", "asr.mock", "tts.edge"] }
```

---

## 4. 配置管理 `/config`

读写 `config.yaml` 与 `persona_config.yaml`。**修改后需要重启服务才会让插件实际生效**（当前未实现热重载）。

### 4.1 `GET /config/llm`

获取当前 LLM 配置（来自 `config.yaml` 的 `Plugin.llm.params`）。

**响应模型**

| 字段       | 类型 | 默认                          |
|------------|------|-------------------------------|
| `api_base` | str  | `"https://api.deepseek.com"`  |
| `api_key`  | str  | `""`                          |
| `model`    | str  | `"deepseek-v4-pro"`           |

### 4.2 `PUT /config/llm`

整体替换 LLM 配置。请求体同上面的响应模型。返回更新后的内容。

```bash
curl -X PUT http://localhost:8000/config/llm \
  -H "Content-Type: application/json" \
  -d '{"api_base":"https://api.deepseek.com","api_key":"sk-xxx","model":"deepseek-v4-flash"}'
```

### 4.3 `GET /config/persona`

获取当前人格配置（来自 `persona_config.yaml`）。

**响应模型**

| 字段                | 类型                 | 说明                                        |
|---------------------|----------------------|---------------------------------------------|
| `identity`          | object               | `name / age / occupation / background / personality_type` |
| `language_style`    | object (任意键值对)  | 语言风格相关字段                            |
| `output_format`     | object (任意键值对)  | 输出格式约束、情绪标签、正反例              |
| `behavior_patterns` | object (任意键值对)  | 应答策略、互动风格、情绪反应                |
| `knowledge_domains` | object (任意键值对)  | 知识范围、边界                              |

### 4.4 `PUT /config/persona`

整体替换人格配置，请求体同上面的响应模型。返回更新后的内容。

---

## 5. 错误处理

| 场景                                | 状态码 | 响应体                                  |
|-------------------------------------|--------|-----------------------------------------|
| 配置中未装配某个 kind 的插件        | 500    | `{"detail": "未注册 {kind} 插件"}`      |
| PluginManager 未初始化              | 500    | `RuntimeError: PluginManager 未初始化`  |
| LLM/TTS 上游异常（如鉴权/网络）     | 500    | 由 httpx/edge-tts 抛出的异常被透传      |
| 请求体校验失败                      | 422    | FastAPI 默认的字段级错误                |

---

## 6. 消息协议（接口背后）

API 路由内部统一通过 `PluginManager.dispatch(Message)` 调用插件，便于排查问题时对照阅读：

| API 路由              | 内部消息序列                                                                 |
|-----------------------|------------------------------------------------------------------------------|
| `POST /chat`          | `llm.chat` → `llm.reply`                                                     |
| `POST /chat/stream`   | `llm.chat.stream` （通过 `meta.on_delta` 回调推送增量） → `llm.reply`        |
| `POST /tts`           | `tts.synthesize` → `tts.audio`                                               |
| `POST /pipeline`      | `asr.transcribe` → `asr.text` → `llm.chat` → `llm.reply` → `tts.synthesize` → `tts.audio` |

参见 [`PROJECT.md`](./PROJECT.md) 的「消息类型约定」「数据流」章节。

---

## 7. 端口与跨域

- 默认监听 `127.0.0.1:8000`，可由 `uvicorn` 参数调整
- **目前未启用 CORS**。如前端跨域调用，请在 `src/api/__init__.py` 中追加 `CORSMiddleware`：

```python
from fastapi.middleware.cors import CORSMiddleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
```
