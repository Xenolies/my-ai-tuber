# 开发文档（DEVELOPMENT.md）

面向参与本项目的开发者。聚焦"如何上手、如何扩展、如何调试"。
架构概览见 [`PROJECT.md`](./PROJECT.md)，HTTP 接口规范见 [`API.md`](./API.md)，本文不再重复。

---

## 1. 项目速览

- 定位：**LLM 作为底层核心，能力（ASR/TTS/Filter/未来的 OCR/RAG）均以插件形式接入**的对话/语音系统。
- 后端：Python 3.11 + FastAPI + httpx + edge-tts。
- 前端：原生 HTML/JS（无构建系统）+ PixiJS + pixi-live2d-display。
- 入口：
  - CLI：`python -m src.main`
  - HTTP：`uvicorn src.api:app --reload`
  - 对话页：`http://localhost:8000/live2d`
  - 管理后台：`http://localhost:8000/admin`

---

## 2. 环境搭建

### 2.1 依赖

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
```

`requirements.txt` 当前的关键依赖：`fastapi`、`uvicorn[standard]`、`httpx`、`edge-tts`、`pyyaml`。

### 2.2 配置文件

- `config/config.yaml` —— **插件装配清单**，启动时被 `register_from_config` 解析为插件实例。`api_key` 等敏感字段写在这里，注意**不要提交到公开仓库**。
- `config/persona_config.yaml` —— 角色人设，启动时被拼接为 system prompt 注入 LLM。
- `config/config_default.yaml` —— 配置模板，用于初次拉仓库后复制成 `config.yaml`。

> 推荐做法：把 `config.yaml` 加进 `.gitignore`，仓库里只留 `config_default.yaml`。

### 2.3 验证

```bash
uvicorn src.api:app --reload --port 8000
```

打开 `http://localhost:8000/admin`，能看到三 Tab（插件 / LLM / 人设）且**插件列表非空**就说明启动正常。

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
│   │   ├── plugin_manager.py    # 注册表 + 路由
│   │   └── persona.py           # 人设加载与 system_prompt 构建
│   ├── plugins/                 # 各 kind 实现
│   │   ├── llm/                 # base + mock + deepseek
│   │   ├── asr/                 # base + mock
│   │   ├── tts/                 # base + edge_tts
│   │   └── filter/              # base + emotion（情绪标签提取）
│   ├── api/                     # HTTP 接口层
│   │   ├── __init__.py          # FastAPI app + lifespan + 静态挂载
│   │   ├── deps.py              # 全局 PM 单例 + 配置 IO
│   │   └── routers/             # chat / pipeline / config / plugins
│   └── main.py                  # CLI 入口
├── web/                         # 前端
│   ├── index.html, app.js, style.css   # 对话主页
│   └── admin/                   # 管理后台（独立 SPA-ish 页面）
│       ├── index.html, admin.js, admin.css
└── Live2d/                      # Live2D 模型资源（不进 git）
```

模块依赖方向：`api / main → core ← plugins`。`core` 不依赖具体插件，`plugins` 也不感知 HTTP 层，反过来同样。**新增一个 kind 不需要改 core**。

---

## 4. 关键概念回顾

### 4.1 Message 协议

所有跨插件通信走 `Message`：

```python
Message(type="llm.chat", payload="你好", source="api", target="llm.deepseek", meta={...})
```

- `target`：插件 `name`，`PluginManager.dispatch` 据此路由。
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
| `llm.chat.stream` | `llm.reply` | `str → str`（增量走回调，最终 reply 是拼好的全文）|
| `tts.synthesize` | `tts.audio` | `str → bytes(mp3)` |
| `filter.process` | `filter.result` | `str → {"clean_text": str, "marks": [...]}` |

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

3. 重启服务。**不需要改任何路由代码**——`/chat` 通过 `first_plugin_of(pm, "llm")` 自动选中第一个 `kind=llm` 的插件。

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

2. 实现 `paddle_ocr.py`，配置里加 `ocr` 段，重启。
3. 业务端使用：

```python
target = first_plugin_of(pm, "ocr")
result = pm.dispatch(Message(type="ocr.recognize", payload=img_bytes, target=target, source="api"))
```

### 5.3 添加新的 HTTP 路由

1. 在 `src/api/routers/` 新建文件，导出 `router = APIRouter(prefix="/xxx", tags=["..."])`。
2. 通过 `from ..deps import get_pm, first_plugin_of` 拿到 PluginManager。
3. 调用插件**必须用** `await asyncio.to_thread(pm.dispatch, msg)` 包裹（dispatch 是同步的，直接 await 会阻塞事件循环）。
4. 在 `src/api/__init__.py` 里 `app.include_router(...)`。

模板：

```python
@router.post("/foo", response_model=FooResp)
async def foo(req: FooReq):
    pm = get_pm()
    target = first_plugin_of(pm, "llm")    # 抛 RuntimeError
    msg = Message(type="llm.chat", payload=req.text, source="api", target=target)
    out = await asyncio.to_thread(pm.dispatch, msg)
    return FooResp(reply=out.payload)
```

---

## 6. 前端结构

### 6.1 两套页面，独立维护

| 路径 | 页面 | 静态挂载 |
|---|---|---|
| `/live2d` | 对话主页（Live2D + 字幕 + 输入） | `/static` → `web/` |
| `/admin` | 管理后台（插件 / 配置） | `/admin-static` → `web/admin/` |

两者不共享 JS/CSS，是有意为之——管理后台不依赖 PixiJS、Live2D，加载快、互不干扰。

### 6.2 对话页核心流程（`web/app.js`）

```
用户点发送
   │
   ▼
fetch('/chat/stream')              ← SSE：边收 emotion/text 事件边渲染
   │
   ▼
拿到 done.clean_text
   │
   ▼
fetch('/tts', { text, apply_filter: false })   ← 拿 mp3 blob
   │
   ▼
new Audio(URL.createObjectURL(blob)).play()
```

注意：`apply_filter: false` 是因为 SSE 阶段已经走过一次 filter，clean_text 不含 `[tag]`，再 filter 是浪费。

### 6.3 管理后台（`web/admin/`）

- `admin.js` 用一个简单的 Tab 切换 + `jsonFetch` 工具函数封装 fetch。
- 三个面板：
  - **插件**：`GET /plugins` 渲染只读列表
  - **LLM 配置**：`GET/PUT /config/llm`，普通 form
  - **人设配置**：`GET/PUT /config/persona`，**用 JSON textarea + 格式化按钮**（结构嵌套 5 层、字段动态，硬写表单 schema 漂移成本太高）
- **保存配置后必须重启服务**：`PluginManager` 在 `lifespan` 里一次性装配，运行期不读盘。前端 status 栏明确提示"重启服务后生效"。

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
| `init_plugin_manager()` | 在 lifespan 启动时调用，构造全局单例 |
| `get_pm()` | 各 router 用这个拿 PluginManager |
| `first_plugin_of(pm, kind)` | 拿该 kind 下第一个插件的 name；未注册抛 RuntimeError |

---

## 8. 调试与排查

### 8.1 启动起不来

| 现象 | 排查 |
|---|---|
| `ModuleNotFoundError: src` | 确保从仓库根目录启动；用 `uvicorn src.api:app` 不要进入 src 目录 |
| `KeyError: 'class'` | `config.yaml` 中某个插件少写了 `class:` |
| `ValueError: 插件已注册: xxx` | 同 `name` 重复，检查插件 `name` 字段或配置 |
| `ValueError: ... 必须指定 name` | 子类 `BasePlugin` 漏写了类属性 `name` |

### 8.2 对话页表现异常

| 现象 | 检查点 |
|---|---|
| 字幕一直空 | F12 看 `/chat/stream` 请求是否 200，事件是否 `data:` 开头 |
| 没声音 | 看 `/tts` 是否返回 `audio/mpeg`；浏览器自动播放策略可能拦截首次播放 |
| 表情不切换 | console 看 `[expression]` 日志；模型加载失败会导致 `live2dModel === null` |
| `X-Emotions` 头读不到 | 跨域时检查后端 `Access-Control-Expose-Headers: X-Emotions` 是否生效 |

### 8.3 服务端日志

uvicorn `--reload` 模式下，文件改动会自动重启。注意：

- 修改 `config/*.yaml` **不会**触发 reload（uvicorn 默认只 watch `.py`）。改完配置请手动重启。
- `httpx` 的 timeout 默认 60s；DeepSeek 流式偶尔卡住时会超时报错，可在 `config.yaml` 给 `params.timeout` 调大。

### 8.4 抓 dispatch 链路

最简单的方法是临时在 `PluginManager.dispatch` 加一行 `print(msg.type, msg.target)`。后续若需要持久能力，可在 `core/` 加一个 hook 列表，让外部注册 before/after dispatch 钩子。

---

## 9. 测试

`tests/` 目录目前还很薄。如果要补：

- `core/`：单测 `Message`、`PluginManager.register / dispatch / register_from_config`
- 插件：用 `MockLLM`/`MockASR` 跑端到端
- API：`fastapi.testclient.TestClient` + 注入一个 mock 配置
- 前端：暂无自动化，手动覆盖

CI 暂未配置。

---

## 10. 编码规约

- Python：`from __future__ import annotations`，类型注解尽量写全；中文 docstring 可接受。
- 错误：抛 `ValueError`/`RuntimeError`，路由层统一翻译成 `HTTPException`（参考 `chat.py:_safe_first`）。
- 命名：插件 `name` 用 `{kind}.{impl}` 格式，例如 `llm.deepseek`、`tts.edge`。
- 提交信息：用中文也可，**说清楚改了什么、为什么**。

---

## 11. 已知坑与未完成项

完整 TODO 见 [`TODO.md`](./TODO.md)。这里只列**会绊倒新人**的几条：

1. **配置热重载未实现**：改完配置必须重启服务。
2. **同步插件 + 异步路由**：所有 `pm.dispatch` 调用务必 `await asyncio.to_thread(...)`，否则会阻塞整个事件循环（不仅是当前请求）。
3. **EdgeTTS 在子线程跑独立 event loop**：不要试图把它的 async API 直接 `await` 到 FastAPI 的 loop 里，会因 loop 嵌套出错。
4. **SSE 通过 POST 实现**：浏览器原生 `EventSource` 用不了，前端必须 `fetch + ReadableStream`。
5. **`X-Emotions` 头是 percent-encoded JSON**：HTTP 头只允许 latin-1，中文 tag 必须编码，前端读出来要先 `decodeURIComponent` 再 `JSON.parse`。
6. **PluginManager 的 dispatch 没做错误隔离**：插件 `handle` 抛异常会冒泡到路由层。如果某个插件不稳定，建议在 `handle` 内部自己 try/except 降级。

---

## 12. 路线图（高维度）

短期：

- 配置热重载（监听 yaml mtime，重建 PM）
- 句切分器 + TTS 流式喂入，把首音时延压到 ~1s
- Live2D 表情动画扩充（当前 4 表情 vs 8 情绪）

中期：

- 多插件并存（如同时挂 OpenAI + DeepSeek，按 `name` 显式选）
- WebSocket 全双工通道，覆盖 `/chat/stream` + 流式音频
- OCR / RAG 插件接入

长期：

- 插件依赖排序（目前 `register_from_config` 只按字典顺序）
- 插件级错误隔离 + 健康检查端点
- 前端构建工具链（按需，目前原生足够用）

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
start http://localhost:8000/admin

# 测一发对话
curl -X POST http://localhost:8000/chat -H "Content-Type: application/json" -d "{\"message\":\"你好\"}"

# 列已注册插件
curl http://localhost:8000/plugins
```

## 附录 B：相关文档

- [`PROJECT.md`](./PROJECT.md) — 架构与设计
- [`API.md`](./API.md) — HTTP 接口参考
- [`TODO.md`](./TODO.md) — 待办与已知问题
