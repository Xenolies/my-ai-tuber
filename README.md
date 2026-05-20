```
VirtualHuman/

├─ config/
│   └─ persona_config.json       # 人设/角色特征配置

├─ modules/
│   ├─ dialogue/
│   │   └─ chatbot.py            # 文本对话逻辑
│   │
│   └─ speech/
│       └─ tts.py                # 文本转语音

├─ models/                       # 存放对话/TTS模型
│   ├─ dialogue_model/
│   └─ tts_model/

├─ assets/
│   └─ voice/                     # 可选，生成或存放语音文件

├─ main.py                        # 系统入口
└─ requirements.txt               # Python依赖
```

# LLM Chat 功能

## 快速开始

### 交互式对话

```bash
python src/chatbot.py
```

可选参数：
- `--model_dir`: 模型目录路径
- `--persona`: 人设配置文件路径
- `--max_tokens`: 最大生成token数（默认512）
- `--temperature`: 采样温度（默认0.7）
- `--thinking`: 启用思考模式

### 代码调用

```python
from src.chatbot import ChatBot

# 初始化
bot = ChatBot(
    model_dir="models/llm",
    persona_config_path="config/persona_config.yaml"
)

# 普通对话
response = bot.chat("你好")

# 流式对话
for chunk in bot.stream_chat("给我讲个故事"):
    print(chunk, end="", flush=True)
```

## TODO

- [ ] 多轮对话支持
- [ ] 人设配置加载
- [x] 流式输出
- [ ] 对话历史管理
- [ ] 8-bit量化加速

## 最小 Demo

当前最小链路已经放到 `src/` 下。

运行入口：

```bash
pip install -r requirements.txt
python src/chatbot.py --audio demo.wav --output-audio outputs/reply.mp3
```

说明：

- `ASR` 现在是占位实现，会优先读取同名 `demo.txt` 作为临时转写文本。
- `LLM` 通过 DeepSeek API 调用，配置从 `config/config.yaml` 读取，也可以用 `DEEPSEEK_API_KEY` 覆盖。
- `TTS` 使用 `edge-tts`，输出到你指定的 mp3 文件。
- `src/asr.py` 里已经写了明显的 TODO，后续直接替换成真实语音识别即可。
