# LLM 语音对话系统 — 项目文档

## 1. 项目概述

本项目是一个基于**插件化架构**的对话/语音合成系统，核心流程为：

```
（可选 ASR）→ LLM 对话（支持流式）→ TTS 语音合成
```

设计思想：**LLM 作为底层核心**，ASR / TTS / 以及未来的 OCR、RAG、Filter 等能力一律作为**插件**接入，由统一的 `PluginManager` 注册并调度，插件之间使用统一的 `Message` 消息格式通信。

系统同时提供两种使用入口：

- **CLI 入口**（`src/main.py`）：终端持续运行，文字输入 → 流式打字机式输出回复 → 合成 mp3 并落盘
- **HTTP API**（`src/api`，FastAPI）：提供 `/chat`、`/chat/stream`（SSE 流式）、`/tts`、`/pipeline`、`/plugins`、`/config/...` 等接口，供前端集成

---

## 2. 目录结构

```
llm_test311/
├── config/
│   ├── config.yaml              # 插件装配配置（LLM / ASR / TTS 的 class + params）
│   └── persona_config.yaml      # 角色人设（注入到 LLM 的 system prompt）
├── docs/
│   ├── PROJECT.md               # 本文件
│   └── API.md                   # HTTP API 接口文档
├── output/                      # CLI 模式下保存合成音频（运行时生成）
├── src/
│   ├── main.py                  # CLI 入口（持续运行循环）
│   ├── core/
│   │   ├── message.py           # Message 消息结构
│   │   ├── base_plugin.py       # BasePlugin 抽象基类
│   │   ├── plugin_manager.py    # 插件注册中心 + 消息路由
│   │   └── persona.py           # 人格配置加载 + system_prompt 构建
│   ├── plugins/
│   │   ├── asr/
│   │   │   ├── base.py          # BaseASR 抽象类
│   │   │   └── mock_asr.py      # 模拟 ASR
│   │   ├── llm/
│   │   │   ├── base.py          # BaseLLM 抽象类（支持 chat / chat_stream）
│   │   │   ├── mock_llm.py      # 模拟 LLM
│   │   │   └── deepseek_llm.py  # DeepSeek API 实现（支持 SSE 流式）
│   │   └── tts/
│   │       ├── base.py          # BaseTTS 抽象类
│   │       └── edge_tts_plugin.py  # 基于 edge-tts 的实现
│   └── api/
│       ├── __init__.py          # FastAPI 应用入口（含 lifespan 初始化）
│       ├── deps.py              # 全局 PluginManager / 配置读写 / 工具方法
│       └── routers/
│           ├── chat.py          # /chat、/chat/stream
│           ├── pipeline.py      # /tts、/pipeline
│           ├── plugins.py       # /plugins
│           └── config.py        # /config/llm、/config/persona
└── requirements.txt
```

---

## 3. 架构设计

### 3.1 分层

```
┌──────────────────────────────────────────────────────────┐
│                  入口层 (CLI / FastAPI)                   │
│           src/main.py    │    src/api (uvicorn)          │
├──────────────────────────────────────────────────────────┤
│                  PluginManager (核心调度)                 │
│       注册 / 注销 / 按 kind 查询 / dispatch 消息          │
├──────────────────────────────────────────────────────────┤
│                  插件层（所有能力都是插件）                │
│                                                          │
│   ┌──────────┐    ┌──────────┐    ┌──────────┐         │
│   │   ASR    │    │   LLM    │    │   TTS    │  ...    │
│   │  (mock)  │    │(deepseek)│    │  (edge)  │         │
│   └──────────┘    └──────────┘    └──────────┘         │
│                                                          │
│       所有插件之间通过统一 Message 通信                   │
└──────────────────────────────────────────────────────────┘
```

### 3.2 统一消息格式 — `Message`

源码：`src/core/message.py`

| 字段      | 类型    | 说明                                              |
|-----------|---------|---------------------------------------------------|
| `type`    | `str`   | 消息类型，如 `llm.chat`、`llm.chat.stream`        |
| `payload` | `Any`   | 载荷（文本 / 音频字节 / ...）                     |
| `source`  | `str`   | 发送方标识                                        |
| `target`  | `str`   | 目标插件 `name`（dispatch 据此路由）              |
| `meta`    | `dict`  | 附加元数据（如流式 `on_delta` 回调、`kwargs` 等） |
| `id`      | `str`   | UUID（自动生成）                                  |
| `ts`      | `float` | 时间戳（自动生成）                                |

`Message.reply(type_, payload, **meta)` 会自动交换 source/target 生成响应消息。

### 3.3 插件体系 — `BasePlugin`

源码：`src/core/base_plugin.py`

```python
class BasePlugin(ABC):
    name: str  = ""           # 插件唯一标识，惯例命名 "{kind}.{impl}"
    kind: str  = ""           # 插件类别：asr / llm / tts / ...
    def on_register(self): ...      # 注册时回调（建立连接等）
    def on_unregister(self): ...    # 注销时回调（释放资源）
    @abstractmethod
    def handle(self, msg: Message) -> Message: ...
```

每种 `kind` 提供自己的抽象基类：

- `BaseASR` — `transcribe(audio: bytes) -> str`，消费 `asr.transcribe`，返回 `asr.text`
- `BaseLLM` — `chat(prompt) -> str`；可选 `chat_stream(prompt) -> Iterator[str]`。同时消费 `llm.chat`（一次性）和 `llm.chat.stream`（增量回调）
- `BaseTTS` — `synthesize(text: str) -> bytes`，消费 `tts.synthesize`，返回 `tts.audio`

### 3.4 插件管理器 — `PluginManager`

源码：`src/core/plugin_manager.py`

| 方法                          | 说明                                                          |
|-------------------------------|---------------------------------------------------------------|
| `register(plugin)`            | 注册插件实例，触发 `on_register`                              |
| `unregister(name)`            | 注销插件，触发 `on_unregister`                                |
| `get(name)`                   | 按 `name` 取出插件                                            |
| `get_by_kind(kind)`           | 按 `kind` 取出全部同类插件                                    |
| `dispatch(msg)`               | 按 `msg.target` 路由到对应插件的 `handle()`，返回响应 `Message` |
| `list()`                      | 列出已注册插件名                                              |
| `register_from_config(cfg)`   | 按 yaml 配置 `{class, params}` 动态 import + 实例化 + 注册    |

### 3.5 人格配置（Persona）

源码：`src/core/persona.py`

- `load_persona(path=None)`：读取 `config/persona_config.yaml`
- `build_system_prompt(persona)`：把 identity / language_style / output_format（含 rules、allowed_emotion_tags、正反例）/ behavior_patterns / knowledge_domains 拼成一段 system prompt

在 **CLI 入口** (`src/main.py`) 和 **API 入口** (`src/api/deps.py:init_plugin_manager`) 启动时都会读取人格并写入 LLM 插件的 `system_prompt` 参数，对外行为一致。

---

## 4. 数据流

### 4.1 文本对话（CLI / `/chat` / `/chat/stream`）

```
用户文本 ──► [Message: llm.chat | llm.chat.stream]
           │
           ▼
        LLM 插件 (DeepSeek)
           │
           ▼
        回复文本（流式时通过 meta.on_delta 回调逐片推送）
```

### 4.2 完整音频对话（`/pipeline`）

```
音频 bytes
   ──► [Message: asr.transcribe]  ──► ASR → 文本
                                            │
                                            ▼
                                  [Message: llm.chat] ──► LLM → 回复
                                                            │
                                                            ▼
                                              [Message: tts.synthesize] ──► TTS → mp3 bytes
                                                                                │
                                                                                ▼
                                                                          音频 bytes 响应
```

### 4.3 文本→语音（`/tts`）

```
文本 ──► [Message: tts.synthesize] ──► EdgeTTS → mp3 bytes 响应
```

---

## 5. 消息类型约定

| kind | 输入消息              | 输出消息       | 说明                                  |
|------|-----------------------|----------------|---------------------------------------|
| ASR  | `asr.transcribe`      | `asr.text`     | `payload`: 输入 bytes / 输出 str      |
| LLM  | `llm.chat`            | `llm.reply`    | 一次性返回完整回复                    |
| LLM  | `llm.chat.stream`     | `llm.reply`    | 在 `meta["on_delta"]` 回调中逐片推送；最终响应仍是完整文本 |
| TTS  | `tts.synthesize`      | `tts.audio`    | `payload`: 输入 str / 输出 bytes(mp3) |

`meta["kwargs"]` 用于把额外参数透传给底层方法（如 TTS 的 `voice / rate / volume`、LLM 的 `temperature` 等）。

---

## 6. 配置说明

### 6.1 `config/config.yaml` — 插件装配

```yaml
Plugin:
  llm:
    class: src.plugins.llm.deepseek_llm.DeepSeekLLM
    params:
      api_base: "https://api.deepseek.com"
      api_key:  "sk-xxxxxxxx"
      model:    "deepseek-v4-flash"
  asr:
    class: src.plugins.asr.mock_asr.MockASR
  tts:
    class: src.plugins.tts.edge_tts_plugin.EdgeTTS
    params:
      voice:  "zh-CN-XiaoxiaoNeural"
      rate:   "+0%"
      volume: "+0%"
```

`register_from_config` 会 `importlib.import_module` 指定的 `class` 路径并以 `params` 构造实例。**切换实现只改 yaml 不动代码**。

### 6.2 `config/persona_config.yaml` — 角色人设

定义对话角色（默认是「铃可」）的完整人设。关键段：

- `identity` —— 名字 / 年龄 / 职业 / 背景 / 人格类型
- `language_style` —— 用词 / 句式 / 语气 / 禁忌
- `output_format` —— **输出硬约束**：禁 emoji / 颜文字 / Markdown；情绪用 `[开心]` 等方括号标签；并附正反例
- `behavior_patterns` —— 应答策略、互动风格、情绪反应
- `knowledge_domains` —— 知识范围与边界

启动时这份 yaml 会被 `build_system_prompt()` 转成一段 system prompt 注入 LLM。

---

## 7. 关键实现要点

### 7.1 LLM 流式（阶段 1）

`BaseLLM` 在不破坏 `PluginManager.dispatch` 单消息返回契约的前提下支持流式：

- 调用方在 `meta` 中传入 `on_delta(delta: str)` 回调
- LLM 的 `handle()` 收到 `llm.chat.stream` 时遍历 `chat_stream()` 的迭代器，对每个增量调用回调
- 最终仍返回一个含完整拼接文本的 `llm.reply`

`DeepSeekLLM.chat_stream` 用 `httpx.stream + iter_lines` 解析 DeepSeek 的 SSE，遇到 `data: [DONE]` 结束。

### 7.2 EdgeTTS 异步 → 同步桥接

`edge-tts` 的 API 是 `async` 的，而 `BaseTTS.synthesize` 是同步接口，FastAPI 路由本身又跑在事件循环里。实现策略：

- 单独维护一个 `ThreadPoolExecutor`
- 每次 `synthesize` 在子线程里 `asyncio.new_event_loop()` 跑一个独立 loop，不与外层冲突

### 7.3 FastAPI 中的同步插件调用

所有路由都用 `await asyncio.to_thread(pm.dispatch, msg)` 调用同步的 `dispatch`，避免阻塞事件循环。

### 7.4 SSE 流式接口（`/chat/stream`）

把同步流式回调桥接回事件循环：

- 路由内启用 `Queue + loop.call_soon_threadsafe`
- `on_delta` 推到队列，异步 generator 从队列里取出来按 SSE 格式 `data: {...}\n\n` yield 出去
- 完成后追加 `{"done": true, "reply": "完整文本"}` 事件

---

## 8. 运行方式

### 8.1 依赖

```
edge-tts >= 6.1.16
httpx    >= 0.27.0
fastapi  >= 0.115.0
uvicorn[standard] >= 0.30.0
pyyaml   >= 6.0
```

```bash
pip install -r requirements.txt
```

### 8.2 CLI 模式

```bash
python -m src.main
```

行为：

- 启动时按 `config.yaml` 装配插件、加载 persona
- 终端进入 `你> ` 提示符，**持续运行**
- 每次输入：LLM 流式打字机式输出 → EdgeTTS 合成 → 保存到 `output/reply_NNN.mp3`
- 退出指令：`/quit`、`/exit`、`:q`、`Ctrl+C`
- 每轮打印耗时：总耗时 / LLM 首 token 时延 / LLM 全文耗时 / TTS 耗时 / 落盘耗时

### 8.3 HTTP 服务模式

```bash
uvicorn src.api:app --reload --host 0.0.0.0 --port 8000
```

API 详见 [`docs/API.md`](./API.md)。

---

## 9. 扩展指南

### 9.1 增加新实现（同一个 kind）

例：接入一个新的 LLM 提供商。

1. 新建 `src/plugins/llm/openai_llm.py`，继承 `BaseLLM`，实现 `chat()` 与（可选）`chat_stream()`，设置 `name = "llm.openai"`
2. 修改 `config/config.yaml`：

```yaml
Plugin:
  llm:
    class: src.plugins.llm.openai_llm.OpenAILLM
    params:
      api_key: "..."
      model: "gpt-4o-mini"
```

3. 重启服务，无需改其它代码。

### 9.2 增加新的插件类别（kind）

例：增加 OCR 插件。

1. 新建 `src/plugins/ocr/base.py`，继承 `BasePlugin`，定义 `kind = "ocr"`，声明业务抽象方法（如 `recognize(image: bytes) -> str`），实现 `handle()` 做消息类型校验和方法分派
2. 新建具体实现 `paddle_ocr.py`，继承 `BaseOCR`，实现 `recognize`
3. 在 `config.yaml` 加一节：

```yaml
Plugin:
  ocr:
    class: src.plugins.ocr.paddle_ocr.PaddleOCR
```

4. 业务侧通过 `pm.get_by_kind("ocr")[0]` 拿到实例，或构造 `Message(type="ocr.recognize", target=plugin.name, ...)` 走 `dispatch`

---

## 10. 当前状态与下一步

**已完成**

- ✅ 插件管理器 + 统一消息协议
- ✅ EdgeTTS 接入并通过 HTTP 返回 mp3
- ✅ DeepSeek SSE 流式 + 终端打字机式输出
- ✅ 人格配置加载并注入 system prompt
- ✅ FastAPI 全套接口（含 SSE 流式 `/chat/stream`）

**阶段 2 路线（端到端流式）**

- 句切分器：在 LLM 增量流上按标点/字数切句
- TTS 流式喂入：边出文字边出音频，目标把"首音时延"压到 ~1s
- 前端协议：SSE base64 / 分块二进制 / WebSocket 三选一（待定）

