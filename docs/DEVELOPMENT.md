# 开发文档（DEVELOPMENT.md）

面向参与本项目的开发者。聚焦"如何上手、如何扩展、如何调试"。
架构概览见 [`PROJECT.md`](./PROJECT.md)，HTTP 接口规范见 [`API.md`](./API.md)，本文不再重复。

---

## 1. 项目速览

- 定位：**LLM 作为底层核心，能力（ASR/TTS/Filter/VTS/Danmaku/Memory/Monologue）均以插件形式接入**的对话/语音/直播系统。
- 后端：Python 3.11 + FastAPI + httpx + edge-tts + faster-whisper + Milvus Lite。
- 前端：原生 HTML/JS（无构建系统），仅管理后台一个页面。
- 入口：
  - CLI：`python -m src.main`
  - HTTP：`uvicorn src.api:app --reload`
  - 管理后台：`http://localhost:8000/`
  - 接口文档：`http://localhost:8000/docs`

---

## 2. 环境搭建

### 2.1 依赖

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
```

`requirements.txt` 当前的关键依赖：`fastapi`、`uvicorn[standard]`、`httpx`、`edge-tts`、`pyyaml`、`sounddevice`、`soundfile`、`faster-whisper`、`webrtcvad-wheels`、`pymilvus`、`sentence-transformers`、`blivedm`（git+commit）。

### 2.2 配置文件

- `config/config.yaml` —— **插件装配清单**，启动时被 `register_from_config` 解析为插件实例。`api_key` 等敏感字段写在这里，注意**不要提交到公开仓库**。
- `config/persona_config.yaml` —— 角色人设，启动时被拼接为 system prompt 注入 LLM，`allowed_emotion_tags` 注入 Filter。
- `config/config_default.yaml` —— 配置模板，用于初次拉仓库后复制成 `config.yaml`。
- `config/vts_expression_map.yaml` —— VTS 表情映射（expression files + hotkeys）。

> 推荐做法：把 `config.yaml` 加进 `.gitignore`，仓库里只留 `config_default.yaml`。

### 2.3 验证

```bash
uvicorn src.api:app --reload --port 8000
```

打开 `http://localhost:8000/admin`（或直接 `http://localhost:8000/`），能看到管理后台且**插件列表非空**就说明启动正常。

---

## 3. 目录与模块职责

```
llm_test311/
├── config/                      # YAML 配置（运行时读写）
├── docs/                        # 文档（PROJECT/API/DEVELOPMENT/TODO）
├── output/                      # CLI 模式合成的 mp3 落盘目录（运行时生成）
├── src/
│   ├── core/                    # 框架层：与具体能力无关
│   │   ├── message.py           # Message dataclass
│   │   ├── base_plugin.py       # 抽象基类
│   │   ├── plugin_manager.py    # 注册表 + 路由（dispatch/async_dispatch）
│   │   ├── persona.py           # 人设加载与 system_prompt 构建
│   │   ├── pipeline.py          # 可配置流水线执行器（PipelineExecutor）
│   │   ├── bootstrap.py         # PM 装配公共逻辑（CLI/API 共享）
│   │   ├── live_session.py      # 直播编排层
│   │   ├── permission.py        # 权限角色定义（Role / resolve_bili_role）
│   │   └── logging_setup.py     # 统一日志配置
│   ├── plugins/                 # 各 kind 实现
│   │   ├── llm/                 # base + mock + deepseek
│   │   ├── asr/                 # base + mock + whisper (faster-whisper+VAD)
│   │   ├── tts/                 # base + edge_tts + qwen_tts（含 split_sentences）
│   │   ├── filter/              # base + emotion_filter（含 EmotionStreamer）
│   │   ├── vts/                 # base + vts_plugin + expression_mapper + motion_generator
│   │   ├── danmaku/             # base + bilibili (blivedm)
│   │   ├── memory/              # base + milvus_memory + embedder + summarizer
│   │   └── monologue/           # base + default_monologue
│   ├── api/                     # HTTP 接口层
│   │   ├── __init__.py          # FastAPI app + lifespan + CORS + 静态挂载
│   │   ├── deps.py              # 全局 PM/LiveSession 单例 + 配置 IO + 热重载
│   │   └── routers/             # chat / pipeline / config / live / vts / memory / monologue / devices
│   └── main.py                  # CLI 入口
├── web/                         # 前端
│   └── admin/                   # 管理后台（独立页面）
├── models/                      # 本地模型文件
├── Live2d/                      # Live2D 模型资源（不进 git）
└── tests/                       # 测试脚本
```

模块依赖方向：`api / main → core ← plugins`。`core` 不依赖具体插件，`plugins` 也不感知 HTTP 层。**新增一个 kind 不需要改 core**。

---

## 4. 关键概念回顾

### 4.1 Message 协议

所有跨插件通信走 `Message`：

```python
Message(type="llm.chat", payload="你好", source="api", target="llm.deepseek", meta={...})
```

- `target`：插件 `name`（格式 `{kind}.{impl}`），`PluginManager.dispatch` 据此路由。
- `meta["kwargs"]`：透传给底层方法的参数（如 TTS 的 `voice`、LLM 的 `temperature`）。
- `meta["on_delta"]`：仅 `llm.chat.stream` 用，回调签名 `(delta: str) -> None`。

### 4.2 BasePlugin 生命周期

| 阶段 | 触发时机 | 用途 |
|---|---|---|
| `__init__` | 实例化 | 读参数、做内存初始化 |
| `on_register` | 进入 `PluginManager` 时 | 建外部连接、起后台线程 |
| `handle(msg)` | 每次 `dispatch` 命中时 | 处理一条消息，**必须返回新的 Message** |
| `on_unregister` | 注销时 | 释放 `on_register` 申请的资源 |

**经验法则**：会被 `on_unregister` 释放的资源，就放 `on_register` 申请；只是参数赋值，放 `__init__`。

### 4.3 消息类型一览

| 输入 type | 输出 type | payload 输入 → 输出 |
|---|---|---|
| `asr.transcribe` | `asr.text` | `bytes → str` |
| `llm.chat` | `llm.reply` | `str → str` |
| `llm.chat.stream` | `llm.reply` | `str → str`（增量走 `meta.on_delta` 回调）|
| `tts.synthesize` | `tts.audio` | `str → bytes(mp3)` |
| `filter.process` | `filter.result` | `str → {"clean_text": str, "marks": [...]}` |
| `vts.expression.activate` | `vts.ack` | 按表情名称切换 |
| `vts.hotkey.trigger` | `vts.ack` | 按 hotkeyID 触发 |
| `vts.hotkey.list` | `vts.hotkeys` | 列出可用 hotkey |
| `vts.motion.apply` | `vts.ack` | 应用动态动作参数 |
| `memory.store` | `memory.stored` | 写入一条 |
| `memory.recall` | `memory.results` | 向量检索 |
| `memory.list` | `memory.entries` | 时间倒序列出 |
| `memory.clear` | `memory.cleared` | 批量清除 |
| `memory.update` | `memory.updated` | 编辑一条 |
| `memory.delete` | `memory.deleted` | 删除一条 |
| `monologue.generate` | `monologue.result` | 生成一句自言自语 |

---

## 5. 扩展指南

### 5.1 添加同 kind 新实现（例：接入 OpenAI）

1. 新建 `src/plugins/llm/openai_llm.py`：

```python
from .base import BaseLLM

class OpenAILLM(BaseLLM):
    name = "llm.openai"

    def __init__(self, api_key: str, model: str = "gpt-4o-mini", system_prompt: str = ""):
        super().__init__()
        self.api_key = api_key
        self.model = model
        self.system_prompt = system_prompt

    def on_register(self):
        self._client = httpx.Client(...)

    def on_unregister(self):
        self._client.close()

    def chat(self, prompt: str, **kwargs) -> str:
        ...

    def chat_stream(self, prompt: str, **kwargs):
        yield from ...
```

2. 修改 `config/config.yaml`：

```yaml
Plugin:
  llm:
    class: src.plugins.llm.openai_llm.OpenAILLM
    params:
      api_key: "sk-..."
      model: "gpt-4o-mini"
```

3. 调用 `POST /config/reload` 或重启服务。**不需要改任何路由代码**。

### 5.2 添加新 kind（例：OCR）

1. 新建 `src/plugins/ocr/base.py`：

```python
from abc import abstractmethod
from ...core import BasePlugin, Message

class BaseOCR(BasePlugin):
    kind = "ocr"

    @abstractmethod
    def recognize(self, image: bytes, **kwargs) -> str: ...

    def handle(self, msg: Message) -> Message:
        if msg.type != "ocr.recognize":
            raise ValueError(f"{self.name} 不支持: {msg.type}")
        text = self.recognize(msg.payload, **(msg.meta.get("kwargs") or {}))
        return msg.reply("ocr.text", payload=text)
```

2. 实现 `paddle_ocr.py`，配置里加 `ocr` 段，重启或 reload。
3. 业务端使用：

```python
target = first_plugin_of(pm, "ocr")
result = pm.dispatch(Message(type="ocr.recognize", payload=img_bytes, target=target, source="api"))
```

### 5.3 添加新的 HTTP 路由

1. 在 `src/api/routers/` 新建文件，导出 `router = APIRouter(prefix="/xxx", tags=["..."])`。
2. 通过 `from ..deps import get_pm, safe_first` 拿到 PluginManager。
3. 调用插件**必须用** `await asyncio.to_thread(pm.dispatch, msg)` 或 `await pm.async_dispatch(msg)`。
4. 在 `src/api/__init__.py` 里 `app.include_router(...)`。

模板：

```python
@router.post("/foo", response_model=FooResp)
async def foo(req: FooReq):
    pm = get_pm()
    target = safe_first(pm, "llm")
    msg = Message(type="llm.chat", payload=req.text, source="api", target=target)
    out = await asyncio.to_thread(pm.dispatch, msg)
    return FooResp(reply=out.payload)
```

---

## 6. 前端结构

### 6.1 管理后台（`web/admin/`）

当前唯一维护的前端页面。路由为 `/`（`FileResponse`），静态资源挂载为 `/admin-static`。

- `admin.js` 用 Tab 切换 + `jsonFetch` 工具函数封装 fetch。
- 面板：
  - **插件**：`GET /plugins` 渲染只读列表
  - **LLM 配置**：`GET/PUT /config/llm`，普通 form
  - **人设配置**：`GET/PUT /config/persona`，JSON textarea + 格式化按钮
  - **弹幕配置**：`GET/PUT /config/danmaku`
  - **直播配置**：`GET/PUT /config/live`
  - **自言自语**：`GET/PUT /config/monologue` + monologue 启停按钮
  - **长期记忆**：`GET/PUT /config/memory` + 记忆浏览/搜索/手动写入面板
  - **ASR 配置**：`GET/PUT /config/asr` + mock/whisper 切换
  - **直播监控**：`GET /live/status` 轮询，显示运行状态、队列堆积等
- **保存后可通过"热重载"按钮调用 `POST /config/reload`，无需重启服务。**

### 6.2 历史遗留

`web/index.html`、`web/app.js` 等对话页文件已不挂载。`/live2d` 路由已移除。

---

## 7. 配置 IO 的内部约定

`src/api/deps.py` 提供以下函数，**所有配置读写都走它们**，不要在 router 里直接读文件：

| 函数 | 作用 |
|---|---|
| `get_full_config()` | 读取整份 `config.yaml` |
| `get_plugin_config()` | 取 `Plugin` 子树 |
| `get_llm_config()` | 取 `Plugin.llm.params` |
| `save_llm_config(data)` | 整体替换 `Plugin.llm.params` 后落盘 |
| `get_persona_config()` | 读取 `persona_config.yaml` |
| `save_persona_config(data)` | 整体替换并落盘 |
| `get_danmaku_config()` | 取 `Plugin.danmaku.params` |
| `save_danmaku_config(data)` | 整体替换弹幕 params 后落盘 |
| `get_live_section()` | 取顶层 `LiveSession` 段 |
| `save_live_section(data)` | 整体替换并落盘 |
| `get_monologue_config()` | 取顶层 `Monologue` 段 |
| `save_monologue_config(data)` | 整体替换并落盘 |
| `get_memory_config()` | 取顶层 `Memory` 段 |
| `save_memory_config(data)` | 整体替换并落盘 |
| `get_asr_config()` | 取 `Plugin.asr` 完整段（含 class + params） |
| `save_asr_config(data)` | 整体替换并落盘 |
| `init_plugin_manager()` | 在 lifespan 启动时调用，构造全局 PM + LiveSession 单例 |
| `get_pm()` | 各 router 用这个拿 PluginManager |
| `get_live()` | 各 router 用这个拿 LiveSession |
| `first_plugin_of(pm, kind)` | 拿该 kind 下第一个插件的 name；未注册抛 RuntimeError |
| `safe_first(pm, kind)` | 同 `first_plugin_of`，但 RuntimeError 翻译成 HTTP 500 |
| `reload()` | 热重载：重读配置、重建 PM 与 LiveSession |
| `shutdown()` | 退出时停掉所有运行中的 session 和线程 |

---

## 8. 调试与排查

### 8.1 启动起不来

| 现象 | 排查 |
|---|---|
| `ModuleNotFoundError: src` | 确保从仓库根目录启动；用 `uvicorn src.api:app` 不要进入 src 目录 |
| `KeyError: 'class'` | `config.yaml` 中某个插件少写了 `class:` |
| `ValueError: 插件已注册: xxx` | 同 `name` 重复，检查插件 `name` 字段或配置 |
| `ValueError: ... 必须指定 name` | 子类 `BasePlugin` 漏写了类属性 `name` |

### 8.2 直播异常

| 现象 | 检查点 |
|---|---|
| 弹幕收不到 | room_id 是否填的长号；sessdata 是否过期；blivedm 是否安装正确 |
| 没声音 | `audio_output_device` 子串是否匹配 VB-CABLE 设备名；查看 `GET /devices/audio` |
| 表情不切换 | VTS 是否已连接；hotkeyID 是否与 `vts_expression_map.yaml` 一致 |
| ASR 无识别 | `GET /config/asr` 确认 impl 为 whisper；检查 input_device |
| 自言自语不触发 | `GET /config/monologue` 确认 enabled=true；`GET /monologue/status` 确认 running=true |

### 8.3 服务端日志

uvicorn `--reload` 模式下，文件改动会自动重启。注意：

- 修改 `config/*.yaml` **不会**触发 reload（uvicorn 默认只 watch `.py`）。改完配置请调用 `POST /config/reload` 或手动重启。
- `httpx` 的 timeout 默认 60s；DeepSeek 流式偶尔卡住时会超时报错，可在 `config.yaml` 给 `params.timeout` 调大。

### 8.4 抓 dispatch 链路

最简单的方法是临时在 `PluginManager.dispatch` 加一行 `print(msg.type, msg.target)`。也可在 `core/` 加 hook 列表让外部注册 before/after dispatch 钩子。

### 8.5 SSE 流调试

```bash
# 查看原始 SSE 事件
curl -N -X POST http://localhost:8000/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"message":"你好"}'
```

---

## 9. 测试

`tests/` 目录当前包含：

- `test_mvp.py` — 早期集成测试
- `test_danmaku.py` — 弹幕模块 31 个用例
- `test_qwen_tts.py` — QwenTTS 测试
- `test_api.py` — API 层测试（新增中）

手动跑：

```bash
python tests/test_danmaku.py
python tests/test_qwen_tts.py
```

CI 暂未配置。建议后续补：
- `test_emotion_filter.py`：覆盖标签拆分、流式状态机
- `test_live_session.py`：用 mock PM 跑一遍 `_process_one`
- `test_memory.py`：MilvusMemory 写入/召回 mock
- `test_config_router.py`：fastapi.testclient 跑所有 `/config/*` 接口

---

## 10. 编码规约

- Python：`from __future__ import annotations`，类型注解尽量写全；中文 docstring 可接受。
- 错误：抛 `ValueError`/`RuntimeError`，路由层统一翻译成 `HTTPException`（使用 `deps.safe_first`）。
- 命名：插件 `name` 用 `{kind}.{impl}` 格式，例如 `llm.deepseek`、`tts.edge`、`vts.default`。
- 提交信息：用中文也可，**说清楚改了什么、为什么**。

---

## 11. 已知坑与未完成项

完整 TODO 见 [`TODO.md`](./TODO.md)。这里只列**会绊倒新人**的几条：

1. **改配置后调 `/config/reload` 即可，无需重启服务**。但 `--reload` 只 watch `.py`，改 yaml 不会自动触发。
2. **同步插件 + 异步路由**：所有 `pm.dispatch` 调用务必 `await asyncio.to_thread(...)`，否则会阻塞整个事件循环（不仅是当前请求）。
3. **EdgeTTS 在子线程跑独立 event loop**：不要试图把它的 async API 直接 `await` 到 FastAPI 的 loop 里，会因 loop 嵌套出错。
4. **SSE 通过 POST 实现**：浏览器原生 `EventSource` 用不了，前端必须 `fetch + ReadableStream`。
5. **`X-Emotions` 头是 percent-encoded JSON**：HTTP 头只允许 latin-1，中文 tag 必须编码，前端读出来要先 `decodeURIComponent` 再 `JSON.parse`。
6. **PluginManager 的 dispatch 没做错误隔离**：插件 `handle` 抛异常会冒泡到路由层。如果某个插件不稳定，建议在 `handle` 内部自己 try/except 降级。
7. **blivedm 没发到 PyPI**：必须通过 git+commit 安装，commit 失效需手动换。
8. **webrtcvad** 必须用 `webrtcvad-wheels`（Windows 不需要编译），import 名仍是 `webrtcvad`。
9. **Milvus Lite Windows**：`db_path` 用 ASCII 路径，避免中文路径踩 SQLite locking 问题。

---

## 12. 路线图（高维度）

短期：

- 礼物 / SC / 上舰弹幕事件扩展
- 流式 LLM 接入直播（按句触发 TTS，降首句延迟）
- Live2D 表情动画扩充
- 前端 JS 模块化拆分

中期：

- WebSocket 全双工通道，覆盖 `/chat/stream` + 流式音频
- 多插件并存选路（同时挂多个 LLM/TTS 实现，运行时切换）
- 直播日志持久化
- OCR / RAG 插件接入

长期：

- 插件依赖排序
- 插件级错误隔离 + 健康检查端点
- 分布式能力（多机分担 TTS/ASR）

---

## 附录 A：常用一行命令

```bash
# 启服务（开发）
uvicorn src.api:app --reload --port 8000

# 启 CLI
python -m src.main

# 看接口文档
start http://localhost:8000/docs

# 看管理后台
start http://localhost:8000

# 测一发对话
curl -X POST http://localhost:8000/chat -H "Content-Type: application/json" -d "{\"message\":\"你好\"}"

# 列已注册插件
curl http://localhost:8000/plugins

# 热重载配置
curl -X POST http://localhost:8000/config/reload

# 直播状态
curl http://localhost:8000/live/status

# 列音频设备
curl http://localhost:8000/devices/audio

# 测 SSE 流
curl -N -X POST http://localhost:8000/chat/stream -H "Content-Type: application/json" -d "{\"message\":\"你好\"}"
```

## 附录 B：相关文档

- [`PROJECT.md`](./PROJECT.md) — 架构与设计
- [`API.md`](./API.md) — HTTP 接口参考
- [`TODO.md`](./TODO.md) — 待办与已知问题
