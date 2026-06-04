# 铃可 — LLM 驱动的 AI 虚拟主播系统

基于**插件化架构**的对话/语音系统，支持 B 站直播弹幕接入、VTube Studio 动作控制、长期记忆、自言自语等。LLM / ASR / TTS / Filter / Memory / VTS / Danmaku 等所有能力均以插件形式接入，由统一的 PluginManager 注册调度。

## 快速开始

```bash
# 1. 安装依赖 (Python 3.11)
pip install -r requirements.txt

# 2. 准备配置文件
cp config/config_default.yaml config/config.yaml
# 编辑 config/config.yaml，填入 DeepSeek API Key 等信息

# 3. 启动 HTTP 服务
uvicorn src.api:app --reload --port 8000

# 4. 打开浏览器
#    管理后台:        http://localhost:8000/
#    接口文档:        http://localhost:8000/docs
```

> **注意**：必须从仓库根目录启动，不要进入 `src/` 目录，否则会触发 `ModuleNotFoundError: src`。

## 架构概览

```
用户输入（文本 / 语音 / 弹幕）
        │
        ▼
┌───────────────────────────────────────────┐
│           PluginManager (核心调度)          │
│     注册/注销/按 kind 查询/dispatch 消息     │
├───────────────────────────────────────────┤
│              插件层（全部通过 Message 通信）   │
│                                           │
│  ┌──────┐ ┌──────┐ ┌──────┐ ┌────────┐   │
│  │ LLM  │ │ TTS  │ │ ASR  │ │ Filter │   │
│  │DeepSeek│ │Edge/│ │Whisper│ │Emotion │   │
│  │      │ │Qwen │ │  +VAD │ │  Tag   │   │
│  └──────┘ └──────┘ └──────┘ └────────┘   │
│                                           │
│  ┌──────┐ ┌──────┐ ┌──────┐ ┌────────┐   │
│  │ VTS  │ │弹幕  │ │记忆  │ │自言自语│   │
│  │Live2D│ │Bilibili│ │Milvus│ │Monologue│  │
│  └──────┘ └──────┘ └──────┘ └────────┘   │
└───────────────────────────────────────────┘
        │
        ▼
  输出（文字 / 语音 / Live2D 动作 / VTS 表情）
```

模块依赖方向：**`api / main → core ← plugins`**。`core` 不依赖具体插件，`plugins` 不感知 HTTP 层。新增一个插件 kind 无需改动 core 层代码。

## 目录结构

```
├── config/
│   ├── config.yaml              # 插件装配清单（含 API Key，勿提交）
│   ├── config_default.yaml      # 配置模板
│   ├── persona_config.yaml      # 角色人设（铃可）
│   └── vts_expression_map.yaml  # VTS 表情映射
├── src/
│   ├── core/                    # 框架层（与具体能力无关）
│   │   ├── message.py           # Message 统一消息载体
│   │   ├── base_plugin.py       # BasePlugin 抽象基类
│   │   ├── plugin_manager.py    # 插件注册表 + dispatch 路由
│   │   ├── persona.py           # 人设加载 + system_prompt 构建
│   │   ├── pipeline.py          # 可配置流水线执行器
│   │   ├── bootstrap.py         # PM 装配公共逻辑（CLI/API 共享）
│   │   ├── live_session.py      # 直播编排层
│   │   ├── permission.py        # 权限角色定义
│   │   └── logging_setup.py     # 日志配置
│   ├── plugins/                 # 各 kind 实现
│   │   ├── llm/                 # DeepSeekLLM / MockLLM
│   │   ├── tts/                 # EdgeTTS / QwenTTS
│   │   ├── asr/                 # WhisperASR (faster-whisper + VAD) / MockASR
│   │   ├── filter/              # EmotionFilter (情绪标签提取与流式解析)
│   │   ├── vts/                 # VTube Studio 插件 + 表情映射 + 动作生成器
│   │   ├── danmaku/             # B 站直播弹幕 (blivedm)
│   │   ├── memory/              # 长期记忆 (Milvus Lite + Embedder + Summarizer)
│   │   └── monologue/           # 自言自语生成
│   ├── api/                     # FastAPI 入口 + 路由
│   │   ├── __init__.py          # App 创建 + lifespan + CORS
│   │   ├── deps.py              # PM 单例 + 配置 IO + 热重载
│   │   └── routers/             # chat / pipeline / config / live / vts / memory / monologue / devices
│   └── main.py                  # CLI 入口（本地测试用）
├── web/                         # 前端
│   ├── index.html, app.js       # （历史遗留，已不挂载）
│   └── admin/                   # 管理后台（独立页面）
├── docs/                        # 项目文档
│   ├── PROJECT.md               # 架构与设计
│   ├── DEVELOPMENT.md           # 开发指南
│   ├── API.md                   # HTTP API 参考
│   └── TODO.md                  # 待办清单
└── tests/                       # 测试脚本
```

## 功能特性

### 对话引擎

- **LLM 多后端**：当前接入 DeepSeek API（OpenAI 兼容协议），可轻松扩展到其他 LLM
- **流式输出**：SSE 流式对话，前端逐字渲染，支持情绪标签实时解析
- **流式 TTS**：`/chat/stream-tts` 端点按句边界实时合成语音，降低首音延迟
- **人设系统**：YAML 配置角色身份、语言风格、情绪表达、知识边界，自动构建 system prompt
- **多轮对话**：短期记忆滑动窗口 + 长期记忆向量检索（Milvus）

### 语音能力

- **TTS**：支持 Edge TTS（免费在线）和 Qwen3-TTS（本地模型），多发音人可选
- **ASR**：基于 faster-whisper + webrtcvad 的本地实时语音识别，支持 VAD 静音断句、幻觉过滤
- **音频播放**：支持 sounddevice 播放到指定设备（如 VB-CABLE 虚拟声卡）

### 直播集成

- **B 站弹幕**：通过 blivedm 接入直播弹幕，支持身份识别（管理员/舰长/SC/观众）和优先级排队
- **VTube Studio**：通过 VTS WebSocket 插件控制 Live2D 表情与动作，支持 hotkey 映射和 LLM 动态动作生成
- **自言自语**：空闲一段时间自动触发 monologue，节奏随机抖动避免机械感

### 情绪与动作

- **情绪标签**：LLM 输出 `[开心]` `[害羞]` `[疑惑]` 等标签，自动映射 Live2D 表情
- **动态动作**：LLM 可根据上下文动态生成 Live2D 参数（头部、身体等），替代固定表情映射
- **口型同步**：配合 VTS 麦克风同步，后端播放 TTS → 虚拟声卡 → VTS 自动驱动口型

### 长期记忆

- **向量存储**：Milvus Lite 本地文件模式（零配置）或远程服务器模式
- **自动记录**：每轮对话自动写入；用户说"记住"时额外写入 manual 记录
- **智能召回**：每次 LLM 调用前自动检索相关记忆，注入 system prompt
- **摘要压缩**：可选用本地 summarizer 模型对长对话做摘要后再入库

### 前端

- **管理后台**：可视化配置 LLM / 人设 / 弹幕 / 直播 / ASR / 自言自语 / 长期记忆，JSON 编辑器支持一键格式化。支持配置热重载（`POST /config/reload`），无需手动重启服务。
- **直播监控**：实时显示直播状态、队列堆积、VTS 连接等监控指标

### CLI 模式

```bash
python -m src.main
```

终端持续运行：输入文字 → 流式打字输出 → TTS 合成 → 落盘到 `output/`。每轮打印 LLM 首 token 时延和全文耗时。支持空闲自动自言自语。

## 配置说明

### `config/config.yaml` — 插件装配

每个 kind 段指定 `class`（完整 import 路径）和 `params`（透传给构造函数），切换实现只改 yaml、不动代码：

```yaml
Plugin:
  llm:
    class: src.plugins.llm.deepseek_llm.DeepSeekLLM
    params:
      api_base: "https://api.deepseek.com"
      api_key: "sk-xxx"
      model: "deepseek-v4-pro"
  tts:
    class: src.plugins.tts.edge_tts_plugin.EdgeTTS
    params:
      voice: "zh-CN-XiaoxiaoNeural"
  asr:
    class: src.plugins.asr.whisper_asr.WhisperASR
    params:
      model_size: "base"
      device: "cpu"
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
      sessdata: ""
  memory:
    class: src.plugins.memory.milvus_memory.MilvusMemory
    params:
      db_path: "data/memory.db"
  monologue:
    class: src.plugins.monologue.default_monologue.DefaultMonologue
```

完整选项见 `config/config_default.yaml`。

### `config/persona_config.yaml` — 角色人设

定义角色"铃可"的完整人设：身份、语言风格、输出格式约束、情绪标签、行为模式、知识边界等。启动时自动渲染为 system prompt 注入 LLM。

## HTTP API 速览

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/chat` | 一次性对话 |
| `POST` | `/chat/stream` | SSE 流式对话 |
| `POST` | `/chat/stream-tts` | SSE 流式对话 + 实时 TTS 合成 |
| `POST` | `/tts` | 文本转语音（返回 mp3） |
| `POST` | `/pipeline` | 完整流水线（ASR→LLM→Filter→TTS） |
| `GET` | `/plugins` | 列出已注册插件 |
| `GET/PUT` | `/config/llm` | LLM 配置读写 |
| `GET/PUT` | `/config/persona` | 人设配置读写 |
| `GET/PUT` | `/config/danmaku` | 弹幕配置读写 |
| `GET/PUT` | `/config/live` | 直播会话配置 |
| `GET/PUT` | `/config/monologue` | 自言自语配置 |
| `GET/PUT` | `/config/memory` | 长期记忆配置 |
| `GET/PUT` | `/config/asr` | ASR 配置（mock/whisper 切换） |
| `POST` | `/config/reload` | 热重载配置（无需重启服务） |
| `POST` | `/live/start` | 启动直播会话 |
| `POST` | `/live/stop` | 停止直播会话 |
| `POST` | `/live/inject` | 管理员注入文本 |
| `GET` | `/live/status` | 直播状态查询 |
| `GET` | `/memory/recent` | 最近记忆列表 |
| `POST` | `/memory/search` | 记忆向量检索 |
| `POST` | `/memory/store` | 手动写入记忆 |
| `POST` | `/memory/clear` | 清除记忆 |
| `PUT` | `/memory/{id}` | 编辑记忆 |
| `DELETE` | `/memory/{id}` | 删除记忆 |
| `POST` | `/monologue` | 生成一句自言自语 |
| `POST` | `/monologue/start` | 启动后台自言自语 |
| `POST` | `/monologue/stop` | 停止后台自言自语 |
| `GET` | `/monologue/status` | 自言自语状态 |
| `GET` | `/vts/hotkeys` | 列出 VTS 可用 hotkey |
| `GET` | `/vts/stream` | VTS 面部参数 SSE 流（调试用） |
| `GET` | `/devices/audio` | 枚举本地音频设备 |

完整文档见 `docs/API.md` 或启动后访问 `http://localhost:8000/docs`。

## 扩展开发

### 接入新 LLM

1. 在 `src/plugins/llm/` 新建类，继承 `BaseLLM`，设 `name = "llm.xxx"`，实现 `chat()` 和 `chat_stream()`
2. 修改 `config.yaml` 中的 `llm.class` 指向新类
3. 重启服务——无需改任何路由代码

### 新增插件类型

1. 在 `src/plugins/<kind>/base.py` 定义抽象基类（设 `kind`，实现 `handle()` 做消息路由）
2. 新建具体实现类
3. 在 `config.yaml` 加对应的 kind 段
4. 重启服务即可

详细步骤见 `docs/DEVELOPMENT.md`。

## 已知限制

- 配置修改后可通过 `POST /config/reload` 热重载，无需重启服务
- LLM 调用是同步的，在 FastAPI 路由中必须用 `asyncio.to_thread` 包裹
- EdgeTTS 在子线程独立 event loop 中运行，不能直接 await 到 FastAPI 主 loop
- CLI 和 HTTP 服务通过 `bootstrap.py` 共享装配逻辑，运行状态互不影响

## 技术栈

| 层级 | 技术 |
|------|------|
| 后端框架 | FastAPI + uvicorn |
| HTTP 客户端 | httpx |
| LLM | DeepSeek API（OpenAI 兼容协议） |
| TTS | edge-tts / Qwen3-TTS |
| ASR | faster-whisper + webrtcvad |
| 向量数据库 | Milvus Lite |
| 嵌入模型 | sentence-transformers (BGE) |
| 前端 | 原生 HTML/JS |
| VTube Studio | VTS WebSocket API |
| 弹幕接入 | blivedm (B 站直播) |

## License

仅供个人学习与研究使用。
