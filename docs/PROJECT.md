# LLM 语音对话系统 — 项目文档

## 1. 项目概述

本项目是一个基于**插件化架构**的对话/语音合成系统，核心流程为：

```
（可选 ASR）→ LLM 对话（支持流式）→ Filter 情绪解析 → TTS 语音合成
```

设计思想：**LLM 作为底层核心**，ASR / TTS / Filter / VTS / Danmaku / Memory / Monologue 等能力一律作为**插件**接入，由统一的 `PluginManager` 注册并调度，插件之间使用统一的 `Message` 消息格式通信。

系统同时提供多种使用入口：

- **CLI 入口**（`src/main.py`）：终端持续运行，文字输入 → 流式打字机式输出回复 → 合成 mp3 并落盘
- **HTTP API**（`src/api`，FastAPI）：提供 `/chat`、`/chat/stream`、`/chat/stream-tts`、`/tts`、`/pipeline`、`/live/*`、`/memory/*`、`/monologue/*` 等接口，供前端集成
- **直播模式**（`LiveSession` + `/live/start`）：后台持续运行，可同时接入 B 站弹幕和本地麦克风，支持长期记忆和自言自语

---

## 2. 目录结构

```
llm_test311/
├── config/
│   ├── config.yaml              # 插件装配配置（LLM / ASR / TTS / Filter / VTS / Danmaku / Memory / Monologue）
│   ├── config_default.yaml      # 配置模板
│   ├── persona_config.yaml      # 角色人设（注入到 LLM 的 system prompt）
│   └── vts_expression_map.yaml  # VTS 表情标签 → hotkey/expression 映射
├── docs/
│   ├── PROJECT.md               # 本文件
│   ├── API.md                   # HTTP API 接口文档
│   ├── DEVELOPMENT.md           # 开发指南
│   └── TODO.md                  # 待办清单
├── output/                      # CLI 模式下保存合成音频（运行时生成）
├── src/
│   ├── main.py                  # CLI 入口（持续运行循环）
│   ├── core/
│   │   ├── message.py           # Message 消息结构
│   │   ├── base_plugin.py       # BasePlugin 抽象基类
│   │   ├── plugin_manager.py    # 插件注册中心 + 消息路由
│   │   ├── persona.py           # 人格配置加载 + system_prompt 构建
│   │   ├── pipeline.py          # 可配置流水线执行器（PipelineExecutor）
│   │   ├── bootstrap.py         # PM 装配公共逻辑（CLI 和 API 共享）
│   │   ├── live_session.py      # 直播编排层（输入→LLM→Filter→VTS→TTS→播放）
│   │   ├── permission.py        # 权限角色定义（Role / resolve_bili_role）
│   │   └── logging_setup.py     # 统一日志配置
│   ├── plugins/
│   │   ├── asr/
│   │   │   ├── base.py          # BaseASR 抽象类（支持回调式主动推送）
│   │   │   ├── mock_asr.py      # 模拟 ASR
│   │   │   └── whisper_asr.py   # faster-whisper + webrtcvad 实现
│   │   ├── llm/
│   │   │   ├── base.py          # BaseLLM 抽象类（支持 chat / chat_stream）
│   │   │   ├── mock_llm.py      # 模拟 LLM
│   │   │   └── deepseek_llm.py  # DeepSeek API 实现（支持 SSE 流式）
│   │   ├── tts/
│   │   │   ├── base.py          # BaseTTS 抽象类 + split_sentences 句切分工具
│   │   │   ├── edge_tts_plugin.py  # 基于 edge-tts 的实现
│   │   │   └── qwen_tts_plugin.py  # 基于 Qwen3-TTS 的本地模型实现
│   │   ├── filter/
│   │   │   ├── base.py          # BaseFilter 抽象类 + EmotionStreamer 流式状态机
│   │   │   └── emotion_filter.py # 情绪标签提取与剥离
│   │   ├── vts/
│   │   │   ├── base.py          # BaseVTS 抽象类
│   │   │   ├── vts_plugin.py    # VTube Studio WebSocket 插件
│   │   │   ├── expression_mapper.py # 表情标签 → VTS 动作映射
│   │   │   └── motion_generator.py  # LLM 动态动作参数生成器
│   │   ├── danmaku/
│   │   │   ├── base.py          # BaseDanmaku 抽象类（回调式推送）
│   │   │   └── bilibili.py      # B 站直播弹幕实现（blivedm）
│   │   ├── memory/
│   │   │   ├── base.py          # BaseMemory 抽象类（store/recall/list/clear）
│   │   │   ├── milvus_memory.py # Milvus Lite 实现（含自动写入/召回策略）
│   │   │   ├── embedder.py      # 文本嵌入器（sentence-transformers / BGE）
│   │   │   └── summarizer.py    # 对话摘要器（Qwen2.5-0.5B-Instruct）
│   │   └── monologue/
│   │       ├── base.py          # BaseMonologue 抽象类
│   │       └── default_monologue.py # 默认实现（调 LLM 生成 → Filter → 返回）
│   └── api/
│       ├── __init__.py          # FastAPI 应用入口（含 lifespan + CORS）
│       ├── deps.py              # 全局 PM/LiveSession 单例 + 配置 IO + 热重载
│       └── routers/
│           ├── chat.py          # /chat、/chat/stream、/chat/stream-tts
│           ├── pipeline.py      # /tts、/pipeline
│           ├── plugins.py       # /plugins
│           ├── config.py        # /config/{llm,persona,danmaku,live,monologue,memory,asr,reload}
│           ├── live.py          # /live/{start,stop,inject,status}
│           ├── memory.py        # /memory/{recent,search,store,clear,update,delete}
│           ├── monologue.py     # /monologue、/monologue/{start,stop,status}
│           ├── vts.py           # /vts/{stream,hotkeys}
│           └── devices.py       # /devices/audio
├── web/
│   └── admin/                   # 管理后台（独立页面）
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
│   ┌──────────┐ ┌──────────┐ ┌──────────┐               │
│   │   ASR    │ │   LLM    │ │   TTS    │               │
│   │mock/whisper│ │deepseek │ │edge/qwen │               │
│   └──────────┘ └──────────┘ └──────────┘               │
│                                                          │
│   ┌──────────┐ ┌──────────┐ ┌──────────┐               │
│   │  Filter  │ │   VTS    │ │ Danmaku  │               │
│   │ Emotion  │ │WebSocket │ │ Bilibili │               │
│   └──────────┘ └──────────┘ └──────────┘               │
│                                                          │
│   ┌──────────┐ ┌──────────┐                             │
│   │  Memory  │ │Monologue │                             │
│   │ Milvus   │ │  LLM生成 │                             │
│   └──────────┘ └──────────┘                             │
│                                                          │
│       所有插件之间通过统一 Message 通信                   │
├──────────────────────────────────────────────────────────┤
│               LiveSession (直播编排层)                    │
│     输入源 (ASR/Danmaku) → LLM → Filter → VTS → TTS → 播放│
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
    kind: str  = ""           # 插件类别：asr / llm / tts / filter / vts / danmaku / memory / monologue
    def on_register(self): ...      # 注册时回调（建立连接等）
    def on_unregister(self): ...    # 注销时回调（释放资源）
    @abstractmethod
    def handle(self, msg: Message) -> Message: ...
```

每种 `kind` 提供自己的抽象基类：

- **BaseASR** — `transcribe(audio: bytes) -> str`；支持 `start()` / `stop()` 回调式主动推送
- **BaseLLM** — `chat(prompt) -> str`；可选 `chat_stream(prompt) -> Iterator[str]`。消费 `llm.chat` 和 `llm.chat.stream`
- **BaseTTS** — `synthesize(text: str) -> bytes`，消费 `tts.synthesize`，返回 `tts.audio`。提供 `split_sentences` 句切分工具
- **BaseFilter** — `filter(text: str) -> FilterResult`，消费 `filter.process`，返回 `filter.result`。提供 `EmotionStreamer` 流式状态机
- **BaseVTS** — 消费 `vts.expression.activate`、`vts.motion.apply`、`vts.hotkey.trigger`、`vts.hotkey.list`
- **BaseDanmaku** — 回调式：`_on_danmaku / _on_gift / _on_super_chat` 等事件
- **BaseMemory** — `store / recall / list / clear / delete / update`
- **BaseMonologue** — `generate(history) -> MonologueResult`，消费 `monologue.generate`

### 3.4 插件管理器 — `PluginManager`

源码：`src/core/plugin_manager.py`

| 方法                          | 说明                                                          |
|-------------------------------|---------------------------------------------------------------|
| `register(plugin)`            | 注册插件实例，触发 `on_register`                              |
| `unregister(name)`            | 注销插件，触发 `on_unregister`                                |
| `get(name)`                   | 按 `name` 取出插件                                            |
| `get_by_kind(kind)`           | 按 `kind` 取出全部同类插件                                    |
| `first_of_kind(kind)`         | 取第一个同类插件的 name                                       |
| `dispatch(msg)`               | 按 `msg.target` 路由到对应插件的 `handle()`，返回响应 `Message` |
| `async_dispatch(msg)`         | 异步版 dispatch（await asyncio.to_thread）                    |
| `list()`                      | 列出已注册插件名                                              |
| `register_from_config(cfg)`   | 按 yaml 配置 `{class, params}` 动态 import + 实例化 + 注册    |

### 3.5 人格配置（Persona）

源码：`src/core/persona.py`

- `load_persona(path=None)`：读取 `config/persona_config.yaml`
- `build_system_prompt(persona)`：把 identity / language_style / output_format（含 rules、allowed_emotion_tags、正反例）/ behavior_patterns / knowledge_domains 拼成一段 system prompt

在 **CLI 入口** (`src/main.py`) 和 **API 入口** (`src/api/deps.py:init_plugin_manager`) 启动时都会通过 `bootstrap.py` 的公共逻辑读取人格并写入 LLM 插件的 `system_prompt` 参数，同时把 `allowed_emotion_tags` 注入到 Filter 插件。

### 3.6 LiveSession — 直播编排层

源码：`src/core/live_session.py`

`LiveSession` 是直播场景的总控制器，它把输入源（弹幕/ASR）、LLM、Filter、VTS（表情/动作）、TTS、音频播放串成一条后台处理流水线：

```
输入入队（优先队列，admin/SC 插队）
  → worker 线程取出一条
  → 记忆召回（异步缓存，不阻塞）
  → LLM chat 整段回复
  → Filter 提取 clean_text + marks
  → VTS 触发表情 / 动作（hotkey 优先，expression file fallback）
  → TTS 合成音频
  → sounddevice 播放到指定设备（如 VB-CABLE）
  → 短期 memory 窗口推进
```

特性：
- 弹幕与 ASR 双输入源，可独立启停
- 管理员命令拦截（`/remember`、`/admin` 等）
- 长时间空闲自动暂停 worker，新输入自动唤醒
- 自言自语（Monologue）独立生命周期，与输入源解耦

---

## 4. 数据流

### 4.1 文本对话（`/chat` / `/chat/stream` / `/chat/stream-tts`）

```
用户文本 ──► [Message: llm.chat | llm.chat.stream]
           │
           ▼
        LLM 插件 (DeepSeek)
           │
           ▼
        回复文本 ──► Filter 插件（情绪标签提取）
           │
           ▼
        clean_text + emotion marks
           │
           ▼ （仅 /chat/stream-tts）
        按句切分 → TTS 插件 → 音频 base64 → SSE 推送给前端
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
                                                [Message: filter.process] ──► Filter → clean_text
                                                                                  │
                                                                                  ▼
                                                                    [Message: tts.synthesize] ──► TTS → mp3 bytes
```

### 4.3 直播流水线（LiveSession）

```
弹幕事件 / 麦克风音频
   ──► 入优先队列
        │
        ▼
   [记忆召回] → [Message: llm.chat] → LLM → 回复
                                            │
                                            ▼
                                  [Message: filter.process] → Filter → clean_text + marks
                                                                      │
                                                                      ▼
                                                     [Message: vts.expression.activate]
                                                     或 [Message: vts.hotkey.trigger]
                                                                      │
                                                                      ▼
                                                          [Message: tts.synthesize] → TTS → 播放
```

---

## 5. 消息类型约定

| kind | 输入消息 | 输出消息 | 说明 |
|------|----------|----------|------|
| ASR | `asr.transcribe` | `asr.text` | `payload`: 输入 bytes / 输出 str |
| LLM | `llm.chat` | `llm.reply` | 一次性返回完整回复 |
| LLM | `llm.chat.stream` | `llm.reply` | 在 `meta["on_delta"]` 回调中逐片推送；最终响应仍是完整文本 |
| TTS | `tts.synthesize` | `tts.audio` | `payload`: 输入 str / 输出 bytes(mp3) |
| Filter | `filter.process` | `filter.result` | `payload`: 输入 str / 输出 `{"clean_text": str, "marks": [...]}` |
| VTS | `vts.expression.activate` | `vts.ack` | 按表情名切换 Live2D expression |
| VTS | `vts.hotkey.trigger` | `vts.ack` | 按 hotkeyID 触发 VTS 动作 |
| VTS | `vts.hotkey.list` | `vts.hotkeys` | 列出可用 hotkey |
| VTS | `vts.motion.apply` | `vts.ack` | 应用 LLM 生成的动态动作参数 |
| Memory | `memory.store` | `memory.stored` | 写入一条记忆 |
| Memory | `memory.recall` | `memory.results` | 向量相似度检索 |
| Memory | `memory.list` | `memory.entries` | 按时间倒序列出 |
| Memory | `memory.clear` | `memory.cleared` | 清除记忆 |
| Memory | `memory.delete` | `memory.deleted` | 删除单条 |
| Memory | `memory.update` | `memory.updated` | 编辑单条 |
| Monologue | `monologue.generate` | `monologue.result` | 生成一句自言自语 |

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
      model:    "deepseek-v4-pro"
  asr:
    class: src.plugins.asr.mock_asr.MockASR
  tts:
    class: src.plugins.tts.edge_tts_plugin.EdgeTTS
    params:
      voice:  "zh-CN-XiaoxiaoNeural"
      rate:   "+0%"
      volume: "+0%"
  filter:
    class: src.plugins.filter.emotion_filter.EmotionFilter
  vts:
    class: src.plugins.vts.vts_plugin.VTSPlugin
    params:
      host: "127.0.0.1"
      port: 8001
  danmaku:
    class: src.plugins.danmaku.bilibili.BilibiliDanmaku
    params:
      room_id: 0
  memory:
    class: src.plugins.memory.milvus_memory.MilvusMemory
    params:
      db_path: "data/memory.db"
  monologue:
    class: src.plugins.monologue.default_monologue.DefaultMonologue
```

`register_from_config` 会 `importlib.import_module` 指定的 `class` 路径并以 `params` 构造实例。**切换实现只改 yaml 不动代码**。

除 `Plugin` 段外，`config.yaml` 还包含：
- **LiveSession** 段：`audio_output_device` 等
- **Monologue** 段：`enabled`、`idle_seconds`、`jitter_seconds`、`history_size`
- **Memory** 段：`enabled`、`history_turns`、`recall_top_k`、`recall_threshold`、`recall_max_chars`、`auto_pick_enabled`

### 6.2 `config/persona_config.yaml` — 角色人设

定义对话角色（默认是「铃可」）的完整人设。关键段：

- `identity` —— 名字 / 年龄 / 职业 / 背景 / 人格类型
- `language_style` —— 用词 / 句式 / 语气 / 禁忌
- `output_format` —— **输出硬约束**：禁 emoji / 颜文字 / Markdown；情绪用 `[开心]` 等方括号标签；并附正反例
- `behavior_patterns` —— 应答策略、互动风格、情绪反应
- `knowledge_domains` —— 知识范围与边界

启动时这份 yaml 会被 `build_system_prompt()` 转成一段 system prompt 注入 LLM，同时 `allowed_emotion_tags` 被注入到 Filter 插件。

### 6.3 `config/vts_expression_map.yaml` — VTS 表情映射

定义情绪标签到 VTS 动作的映射，支持两种模式：

- **expression files**：`mappings.{tag}: "X.exp3.json"`（fallback 模式）
- **hotkeys**：`hotkeys.{tag}: "<hotkeyID>"`（推荐模式，从 `GET /vts/hotkeys` 获取可用 ID 列表）

---

## 7. 关键实现要点

### 7.1 LLM 流式（阶段 1）

`BaseLLM` 在不破坏 `PluginManager.dispatch` 单消息返回契约的前提下支持流式：

- 调用方在 `meta` 中传入 `on_delta(delta: str)` 回调
- LLM 的 `handle()` 收到 `llm.chat.stream` 时遍历 `chat_stream()` 的迭代器，对每个增量调用回调
- 最终仍返回一个含完整拼接文本的 `llm.reply`

`DeepSeekLLM.chat_stream` 用 `httpx.stream + iter_lines` 解析 DeepSeek 的 SSE。

### 7.2 EdgeTTS 异步 → 同步桥接

`edge-tts` 的 API 是 `async` 的，而 `BaseTTS.synthesize` 是同步接口，FastAPI 路由本身又跑在事件循环里。实现策略：

- 单独维护一个 `ThreadPoolExecutor`
- 每次 `synthesize` 在子线程里 `asyncio.new_event_loop()` 跑一个独立 loop，不与外层冲突

### 7.3 FastAPI 中的同步插件调用

所有路由都用 `await asyncio.to_thread(pm.dispatch, msg)` 或 `await pm.async_dispatch(msg)` 调用同步的 `dispatch`，避免阻塞事件循环。

### 7.4 SSE 流式接口（`/chat/stream`、`/chat/stream-tts`）

把同步流式回调桥接回事件循环：

- 路由内启用 `Queue + loop.call_soon_threadsafe`
- `on_delta` 推到队列，异步 generator 从队列里取出来按 SSE 格式 `data: {...}\n\n` yield 出去
- 完成后追加 `{"type": "done", ...}` 事件
- `/chat/stream-tts` 额外按句边界实时触发 TTS 合成，音频以 base64 随 SSE 推送

### 7.5 Filter 流式状态机（EmotionStreamer）

`BaseFilter.make_streamer()` 返回一个 `EmotionStreamer` 实例，支持在 LLM 增量文本流上实时识别 `[tag]` 标签：

- 维护一个内部 buffer 处理不完整的标签（如 `[开` 后面是换行则回退为纯文本）
- `feed(delta)` → 产生 `EmotionEvent(type="emotion"|"text", ...)`
- `flush()` → 清空残留 buffer

### 7.6 长期记忆系统

`MilvusMemory` 插件 + `LiveSession` 内三路写入策略：

1. **turn 自动写入**：每轮对话完成后异步写入 turn 记录
2. **手动写入**：用户说"记住"时 `/remember` 命令触发
3. **auto_pick**：LLM 后处理判断（可选，开销大默认关闭）

召回采用异步缓存模式：在用户输入进入 LLM 之前，后台线程按"上一轮 user prompt"刷新缓存；本轮直接读取缓存结果零延迟注入 system prompt。

### 7.7 配置热重载

`POST /config/reload` → `deps.reload()`：

1. 停掉当前 monologue + live session
2. 卸载旧 PluginManager 中所有插件（触发 `on_unregister` 释放资源）
3. 重读 `config.yaml` + `persona_config.yaml`
4. 重建 PM + LiveSession
5. 若配置里 `monologue.enabled=true` 则自动拉起

---

## 8. 运行方式

### 8.1 依赖

```
edge-tts >= 6.1.16
httpx    >= 0.27.0
fastapi  >= 0.115.0
uvicorn[standard] >= 0.30.0
pyyaml   >= 6.0
sounddevice, soundfile
faster-whisper, webrtcvad-wheels
pymilvus, sentence-transformers
blivedm (git+https)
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
- 每次输入：LLM 流式打字机式输出 → Filter 情绪解析 → TTS 合成 → 保存到 `output/reply_NNN.mp3`
- 退出指令：`/quit`、`/exit`、`:q`、`Ctrl+C`
- 每轮打印耗时：总耗时 / LLM 首 token 时延 / LLM 全文耗时 / TTS 耗时 / 落盘耗时
- 支持空闲自动自言自语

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

3. 重启服务或调用 `POST /config/reload`，无需改其它代码。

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

- ✅ 插件管理器 + 统一消息协议（8 个 kind：LLM / ASR / TTS / Filter / VTS / Danmaku / Memory / Monologue）
- ✅ DeepSeek SSE 流式 + 终端打字机式输出 + SSE 流式对话接口（含实时 TTS）
- ✅ EdgeTTS + Qwen3-TTS 双 TTS 实现
- ✅ faster-whisper + webrtcvad 本地实时 ASR（VAD 静音断句 + 幻觉过滤）
- ✅ EmotionFilter 流式状态机 + 15 种情绪标签
- ✅ 人格配置加载并注入 system prompt
- ✅ VTube Studio WebSocket 插件（表情/动作/hotkey + LLM 动态动作生成）
- ✅ B 站直播弹幕接入（优先级队列 + 身份识别 + 命令拦截）
- ✅ 长期记忆系统（Milvus Lite + Embedder + Summarizer + 三路写入策略 + 异步召回缓存）
- ✅ 自言自语生成（独立生命周期 + 随机抖动）
- ✅ 配置热重载（`POST /config/reload`）
- ✅ FastAPI 全套接口（chat / stream / stream-tts / pipeline / live / memory / monologue / vts / config / devices）
- ✅ LiveSession 直播编排层
- ✅ 可配置流水线执行器（PipelineExecutor）

**阶段 2 路线**

- 礼物 / SC / 上舰 弹幕事件扩展
- 流式 LLM 接入直播（按句触发 TTS，降首句延迟）
- WebSocket 全双工通道
- 前端 JS 模块化拆分

完整 TODO 见 [`TODO.md`](./TODO.md)。
