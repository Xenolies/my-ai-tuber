# LLM 语音对话系统 — 项目文档

## 项目概述

本项目是一个基于插件架构的语音对话系统，核心流程为 **语音输入 → 文本识别 → LLM 对话 → 语音合成**。系统以 LLM 为核心层，ASR（语音识别）、TTS（语音合成）等功能均以插件形式接入，通过统一的消息格式进行通信。

## 目录结构

```
llm_test311/
├── config/
│   ├── config.yaml            # LLM API 配置（模型、密钥、端点）
│   └── persona_config.yaml    # 角色人设配置（铃可）
├── src/
│   ├── main.py                # 入口文件，组装插件并运行 Pipeline
│   ├── core/
│   │   ├── base_plugin.py     # 插件抽象基类
│   │   ├── message.py         # 统一消息结构
│   │   └── plugin_manager.py  # 插件注册中心 & 消息路由
│   └── plugins/
│       ├── asr/               # 语音识别插件
│       │   ├── base.py        # BaseASR 抽象类
│       │   └── mock_asr.py    # Mock 实现
│       ├── llm/               # 大语言模型插件
│       │   ├── base.py        # BaseLLM 抽象类
│       │   └── mock_llm.py    # Mock 实现
│       └── tts/               # 语音合成插件
│           ├── base.py        # BaseTTS 抽象类
│           └── mock_tts.py    # Mock 实现
├── tests/                     # 测试目录
├── models/                    # 模型文件目录
└── requirements.txt           # 依赖：edge-tts
```

## 架构设计

### 核心思想

```
┌─────────────────────────────────────────────────────┐
│                   PluginManager                      │
│         （注册、查找、按 kind 分组、消息路由）          │
├─────────────────────────────────────────────────────┤
│                                                     │
│   ┌─────────┐     ┌─────────┐     ┌─────────┐     │
│   │   ASR   │ ──► │   LLM   │ ──► │   TTS   │     │
│   └─────────┘     └─────────┘     └─────────┘     │
│                                                     │
└─────────────────────────────────────────────────────┘
         ▲                                    │
         │          Message 统一通信           │
    音频输入                              音频输出
```

### 消息结构 (Message)

所有插件间通信使用统一的 `Message` 数据类：

| 字段      | 类型   | 说明                          |
|-----------|--------|-------------------------------|
| `type`    | str    | 消息类型，如 `asr.transcribe` |
| `payload` | Any    | 消息载荷（音频/文本等）       |
| `source`  | str    | 发送方标识                    |
| `target`  | str    | 目标插件名称                  |
| `meta`    | dict   | 附加元数据                    |
| `id`      | str    | UUID，自动生成                |
| `ts`      | float  | Unix 时间戳，自动生成         |

`Message.reply()` 方法可快速创建响应消息（自动交换 source/target）。

### 插件体系

```
BasePlugin (ABC)
├── name: str          # 插件唯一标识，格式 "{kind}.{impl}"
├── kind: str          # 插件类别
├── handle(msg)        # 消息处理入口（抽象方法）
├── on_register()      # 注册生命周期钩子
└── on_unregister()    # 注销生命周期钩子

BaseASR(BasePlugin)    → transcribe(audio: bytes) -> str
BaseLLM(BasePlugin)    → chat(prompt: str) -> str
BaseTTS(BasePlugin)    → synthesize(text: str) -> bytes
```

每个插件类别定义了自己的业务抽象方法，`handle()` 负责消息类型校验和格式转换。

### PluginManager

| 方法            | 功能                                 |
|-----------------|--------------------------------------|
| `register()`    | 注册插件，触发 `on_register()` 钩子  |
| `unregister()`  | 注销插件，触发 `on_unregister()` 钩子|
| `get(name)`     | 按名称获取插件                       |
| `get_by_kind()` | 按类别获取所有插件                   |
| `dispatch(msg)` | 根据 `msg.target` 路由消息到插件     |
| `list()`        | 列出所有已注册插件名称               |

## 数据流 Pipeline

```
音频 bytes
    │
    ▼
┌──────────────────────────────────────┐
│ ASR 插件 (asr.transcribe → asr.text) │
└──────────────────────────────────────┘
    │ 文本 str
    ▼
┌──────────────────────────────────────┐
│ LLM 插件 (llm.chat → llm.reply)     │
└──────────────────────────────────────┘
    │ 回复 str
    ▼
┌──────────────────────────────────────┐
│ TTS 插件 (tts.synthesize → tts.audio)│
└──────────────────────────────────────┘
    │
    ▼
音频 bytes
```

## 消息类型约定

| 插件类别 | 输入消息类型      | 输出消息类型 |
|----------|-------------------|--------------|
| ASR      | `asr.transcribe`  | `asr.text`   |
| LLM      | `llm.chat`        | `llm.reply`  |
| TTS      | `tts.synthesize`  | `tts.audio`  |

## 配置说明

### config.yaml — LLM API 配置

```yaml
LLM_config:
  api: "https://api.deepseek.com"   # API 端点
  key: "sk-xxx"                      # API 密钥
  model: "deepseek-v4-pro"           # 模型名称
```

### persona_config.yaml — 角色人设

定义了对话角色「铃可」的完整人设：

- **身份**：17 岁高中生，温柔细心
- **语言风格**：温柔甜美，长短句结合，柔和语气
- **输出格式约束**：
  - 禁止 emoji、颜文字、Markdown 符号
  - 情绪通过方括号标签表达：`[开心]` `[害羞]` `[疑惑]` `[安慰]` `[惊讶]` `[关心]` `[撒娇]` `[平静]`
  - 输出纯中文口语文本，适配 TTS 朗读
- **知识领域**：校园生活、日常情感、轻小说与动漫、生活小窍门

## 扩展插件指南

实现一个新插件只需三步：

1. **继承对应基类**（如 `BaseLLM`）
2. **实现业务方法**（如 `chat()`）
3. **在 PluginManager 中注册**

示例 — 接入真实 LLM：

```python
from src.plugins.llm.base import BaseLLM

class DeepSeekLLM(BaseLLM):
    name = "llm.deepseek"

    def __init__(self, api_key: str, model: str):
        super().__init__()
        self.api_key = api_key
        self.model = model

    def chat(self, prompt: str, **kwargs) -> str:
        # 调用 DeepSeek API 并返回文本
        ...
```

新增插件类别则继承 `BasePlugin`，定义 `kind` 和 `handle()` 即可。

## 运行方式

```bash
python src/main.py
```

输出示例：

```
[已注册插件] ['asr.mock', 'llm.mock', 'tts.mock']
----------------------------------------
[输入] 音频字节数 = 17
[ASR -> 文本] （模拟转写：来自 17 字节音频的一句话）你好，今天天气不错。
[LLM -> 回复] [MockLLM] 收到「（模拟转写：来自 17 字节音频的一句话）你好，今天天气不错。」，这是一段模拟回复。
[TTS -> 音频] b'<AUDIO:[MockLLM] ...>'
```

## 依赖

- Python 3.11+
- edge-tts >= 6.1.16（TTS 引擎）
