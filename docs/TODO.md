# TODO

> 直播版（VTS + 弹幕 + Whisper）的待办清单。
> 完成一项就把它移到本文末"已完成"或者直接删掉。
>
> 之前基于 Live2D 网页对话页的 TODO 已废弃（Live2D 网页/ CLI 模式已下线），如需查看历史可看 git 记录。

更新时间：2026-05-26

---

## 🔴 必须做（阻塞跑通直播）

### 1. 安装并验证依赖
- [ ] 在当前虚拟环境执行 `pip install -r requirements.txt`
- [ ] 验证 `python -c "import blivedm; from blivedm.models import web; print(blivedm.__file__)"` 不报错
- [ ] 验证 `python -c "import webrtcvad; print(webrtcvad.Vad(2))"` 不报错（注意装的是 `webrtcvad-wheels`，import 名仍是 `webrtcvad`）
- [ ] 验证 `python -c "import sounddevice, soundfile, faster_whisper" `
- [ ] **新增**：验证 `python -c "from pymilvus import MilvusClient; from sentence_transformers import SentenceTransformer; print('memory deps OK')"`（首次会下 torch/transformers，几百 MB）
- [ ] 启动服务 `uvicorn src.api:app --reload --port 8000`，访问 `/admin` 看到直播 tab

### 2. 装 VB-CABLE 配置音频出口
- [ ] 下载安装 [VB-CABLE](https://vb-audio.com/Cable/) 并重启 Windows
- [ ] VTube Studio 把麦克风源选成 "CABLE Output (VB-Audio Virtual Cable)"
- [ ] 管理后台 → 直播 tab → 音频输出 填 `CABLE Input`，保存重启
- [ ] OBS 录音源也选 CABLE Output（让观众听得到）
- [ ] 启动直播，对模型发个测试弹幕，确认嘴巴跟着开合

### 3. Whisper 模型首次下载验证
- [ ] 管理后台 → 直播 tab → ASR 引擎 切到 `whisper`，保存重启
- [ ] 启动直播应自动下 `base` 模型到 `~/.cache/huggingface/`，3060 显存占用 < 2GB
- [ ] 对着麦克风讲话能在"最近输入"看到识别结果
- [ ] 如报 `Could not load library cudnn`：去 NVIDIA 官网下 cuDNN，把 dll 放到 PATH

### 4. B 站房间号填写
- [ ] 管理后台 → 直播 tab → B 站弹幕 填**长号**（直播 URL 末尾数字）
- [ ] 不要填短号；不确定可在浏览器打开直播间后看真实 URL

### 5. 长期记忆切到 Milvus（要用才做）
- [ ] `config/config.yaml` 把 `Plugin.memory.class` 从 `NoopMemory` 切到 `src.plugins.memory.milvus_memory.MilvusMemory`，填 `params`（默认推荐 BGE-small + Qwen2.5-0.5B-Instruct）
- [ ] `Memory.enabled: true`；`auto_pick_enabled` 视成本决定（每轮一次本地小 LLM 推理）
- [ ] 在 `data/` 下能看到 `memory.db` 生成；调 `GET /memory/recent` 返回空列表（已就绪）
- [ ] 重启服务后聊几句，再调 `/memory/recent` 看到 `kind=turn` 的条目

### 6. VTS 表情切到 hotkey 模式（推荐）
- [ ] 在 VTS 客户端给每个目标动作（表情/动画/截图等）绑一个快捷键
- [ ] `GET /vts/hotkeys` 拿到 `hotkeyID` 列表
- [ ] 填到 `config/vts_expression_map.yaml` 的 `hotkeys.{tag}: "<id>"`
- [ ] 重启服务，让 LLM 输出带 `[开心]` 之类的回复，确认 VTS 端触发对应动作
- 旧的 `mappings.{tag}: "X.exp3.json"` 作为 fallback 保留，无需删

---

## 🟡 应该做（功能完善）

### 7. VTS 连接状态可视化
- 现状：`VTSPlugin._connected` 在内部维护，前端看不到；VTS 没开时直播照样能跑（只是没表情/口型）
- 实现：
  - `src/api/routers/vts.py` 加 `GET /vts/status` 返回 `{connected, host, port}`
  - 管理后台监控指标加一格 "VTS"，未连接时标红
  - `admin.js` 的 `loadLive` 里并行拉一次

### 8. 队列堆积监控
- 现状：弹幕高峰时 `LiveSession._queue` 可能堆积（maxsize=200），目前肉眼看不到
- 实现：
  - `LiveSession.status()` 加 `queue_size: self._queue.qsize()`
  - 前端监控卡加一格 "队列长度"，>10 标橙、>50 标红

### 9. 配置变更后的提示
- 现状：保存任何配置都显示"重启服务后生效"，但容易忘
- 实现：保存成功后在 `topbar-hint` 显示 "⚠ 有配置未生效，请重启"，红色，重启前一直挂着
- 进阶（不急）：加 `POST /admin/reload` 接口，内部 `LiveSession.stop()` → `init_plugin_manager()` 重新装配

### 10. 弹幕事件类型扩展
- 现状：只接 `_on_danmaku`（普通弹幕）
- 可扩展：礼物 `_on_gift` / SC `_on_super_chat` / 上舰 `_on_user_toast_v2` / 进场 `_on_interact_word`
- 实现：
  - `BilibiliDanmaku._Handler` 内补对应方法
  - `DanmakuEvent` 加 `event_type: "chat"|"gift"|"sc"|"guard"|"enter"`
  - `LiveSession._render_prompt` 按类型加前缀（如 `[SC ¥30 user] 文本`、`[礼物 user 送了 N 个 X]`），让 LLM 知道这是哪种触发

### 11. 麦克风/输出设备枚举接口
- 现状：管理后台填字符串子串很容易写错
- 实现：
  - 加 `GET /audio/devices` 返回 `sounddevice.query_devices()`（区分 input/output）
  - 前端 ASR `input_device` / Live `audio_output_device` 都改成下拉

### 12. 流式 LLM 接入直播（降首句延迟）
- 现状：`LiveSession._process_one` 用同步 `llm.chat`，等整段回复才开始 TTS，首句延迟 3~5s
- 优化：用 `llm.chat.stream`，按 `。！？\n` 切句，每句立即触发 TTS；多段 audio 按 FIFO 串行播放
- 注意：表情切换还按整段 marks 来做，避免句中频繁切

### 13. 管理后台加 monologue / memory / VTS hotkey 三个面板
- 当前后端已就绪、配置在 yaml 里，前端 UI 还没补
- 实现：
  - 直播 tab 加"自言自语"卡：开/关按钮（POST `/monologue/start` `/monologue/stop`）+ 三个数值（idle/jitter/history）
  - 新增"长期记忆" tab：展示 `/memory/recent`，支持 `/memory/search` 与 `/memory/clear`
  - VTS 面板：列 `/vts/hotkeys`，让用户复制 ID 到 `vts_expression_map.yaml`

---

## 🟢 可以做（小改进）

### 14. 持久化直播记录
- `LiveSession._recent_inputs` 进程重启就丢
- 实现：写到 `output/live_log_YYYYMMDD.jsonl`，每行 `{ts, input, reply, emotions}`

### 15. /admin 鉴权
- 现状：本地服务无鉴权，开外网就裸奔
- 实现：环境变量 `ADMIN_TOKEN` 配单一 token，FastAPI 中间件检查 `Authorization: Bearer ...`；前端 localStorage 存 token

### 16. CLI (`src/main.py`) 去留
- 当前两套独立 PluginManager（CLI 与 API），架构有冗余
- 选项 A：删除 `src/main.py`（直播场景已被 /admin + /live 覆盖）
- 选项 B：保留但只作本地调试，加注释说明不接 LiveSession

### 17. 前端 JS 拆模块
- 现在 `admin.js` ~500 行
- 拆成 `common.js` / `live.js` / `config.js` / `persona.js`，`<script type="module">` 串起来

### 18. 继续补测试覆盖
- 已落地：`tests/test_danmaku.py`（31 cases，覆盖 BilibiliDanmaku 构造/_emit/状态机 + LiveSession 弹幕入队 + admin 命令）
- 还差：
  - `test_emotion_filter.py`：覆盖标签拆分、流式状态机
  - `test_live_session.py`：用 mock PM 跑一遍 `_process_one`（端到端含 LLM/filter/TTS mock）
  - `test_memory.py`：MilvusMemory 写入/召回 mock（不起真 Milvus）
  - `test_config_router.py`：fastapi.testclient 跑 GET/PUT 所有 `/config/*` 接口

### 19. 错误日志聚合
- 现状：异常打到 stderr，没人盯
- 实现：用 `logging.handlers.RotatingFileHandler` 写到 `logs/llm_test311.log`；加 `GET /logs/tail?n=100` 接口

### 20. Milvus 维度漂移自动恢复
- 当前：换 embed 模型后旧 collection 维度对不上会启动报错
- 改进：检测到 mismatch 时自动备份 db 文件并重建 collection；或加 `POST /memory/rebuild` 路由

---

## 已知坑（环境/兼容）

- `blivedm` 没发到 PyPI，必须 git+commit 安装；`requirements.txt` 锁了 `5a55a288`，commit 失效要手动换
- `webrtcvad` 源码包在 Windows 需要 MSVC 编译，必须用 `webrtcvad-wheels`（同名 import）
- `faster-whisper` CUDA 模式依赖 cuDNN，3060 一般装好 CUDA toolkit 就有；缺时手动放 dll 到 PATH
- EdgeTTS 在大陆访问偶尔超时；遇到可换 TTS 或调大 timeout
- 配置改完必须重启 uvicorn；`--reload` 只 watch `.py`，不 watch `config.yaml`
- **Milvus Lite Windows**：`db_path` 用 ASCII 路径，避免中文用户目录踩 SQLite locking 问题
- **本地小 LLM 启动开销**：summarizer 走 lazy load，首次 `/remember` 或 turn 总结会卡 5-15s 加载模型；CPU 推理 0.5B 模型一句 1-3s（已放后台线程不阻塞主对话）
- **召回缓存陈旧**：长期记忆基于"上一轮 user prompt"刷新，本轮换话题时拼入的记忆可能不相关——靠相似度阈值 + LLM 自身忽略消化

---

## 已完成（参考；过段时间可删）

### 本轮（2026-05）

- **长期记忆系统**：新增 `memory` kind（`BaseMemory` / `NoopMemory` / `MilvusMemory`），Milvus Lite + BGE-small + 可选 Qwen2.5-0.5B 总结；写入策略三路（turn 自动 + `/remember` admin 命令 + `auto_pick` LLM 后处理判断）；召回采用异步缓存零延迟拼入 LLM system；管理路由 `/memory/{recent,search,store,clear}`
- **短期记忆配置化**：`LiveSession._history.maxlen` 由 `Memory.history_turns` 控制，不再硬编码
- **VTS 表情快捷键**：新增 `vts.hotkey.trigger` / `vts.hotkey.list` 消息类型；`vts_expression_map.yaml` 加 `hotkeys:` 段；`live_session._trigger_vts_expression` 改 hotkey-first、expression file fallback；新增 `GET /vts/hotkeys` 列表接口
- **自言自语解耦**：`LiveSession.start_monologue / stop_monologue` 独立生命周期，不再随 `start(source)` 起停；HTTP `POST /monologue/start` `POST /monologue/stop` `GET /monologue/status`；`status()` 同时报 `running` 与 `monologue_running` 两个状态
- **弹幕测试用例**：`tests/test_danmaku.py` 31 个用例覆盖 BilibiliDanmaku 构造参数、`_emit` 回调、状态机；`resolve_bili_role` 全分支；LiveSession 端 `_on_danmaku_event` / 优先级 / admin 命令拦截 / worker 端到端（mock）

### 历史
- 弹幕插件骨架（BaseDanmaku + BilibiliDanmaku）
- LiveSession 编排层（input → LLM → Filter → VTS → TTS → 播放）
- `/live/start /live/stop /live/status` 路由
- ASR 主动推送接口（BaseASR.set_callback/start/stop）+ WhisperASR 实现
- TTS 通过 sounddevice 输出到指定设备
- 移除 /live2d 对话页和 web/ 静态挂载，前端聚焦 /admin
- 管理后台直播 tab + 监控卡 + 配置面板（弹幕/音频/ASR）
- `/config/danmaku` `/config/live` `/config/asr` 后端接口
- 全代码加中文 docstring + 关键块注释
- 前端 XSS 修复（textContent 替代 innerHTML）+ Tab 懒加载 + 轮询暂停策略
