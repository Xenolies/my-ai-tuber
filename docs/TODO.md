# 待办事项 (TODO)

更新时间：2026-05-21

按优先级分组列出当前已知、尚未解决的事项。每条都带：
- **影响范围**：影响什么功能 / 体验
- **现状**：当前是什么样
- **建议下一步**：可以怎么动手

---

## 🔴 P0 — 阻塞当前 Demo 体验

### ~~1. Live2D 表情切换没有视觉效果~~ ✅ 已解决

- 根因：前端用了 `expression()`（pixi-live2d-display 0.5+ API），而引入的库是 0.4.0，方法名应为 `setExpression()`
- 同时修复了 `LiveroiD_A-Y01.model3.json` 中 Expressions 路径指向不存在目录的 typo

### 2. 情绪 → 表情映射粗糙

- **影响**：8 个情绪标签 vs 4 个 exp3 文件，导致 `[开心]` 被强行映射到 blush，体验上"应该明显开心的时候只是脸红"。
- **现状**：当前映射：

  | 情绪 | 表情 |
  |---|---|
  | 害羞 / 撒娇 / 开心 | blush |
  | 平静 | cool |
  | 疑惑 / 安慰 | worried |
  | 关心 / 惊讶 | browLink |
- **建议下一步**（按动手成本排序）：
  1. 先把 P0-1 解决了，肉眼确认 4 个表情真实长什么样
  2. 重新调整映射（也许"开心"映射到默认无表情比映射到 blush 更准）
  3. 长期：在 Live2D Cubism 里基于现有模型创建额外的 exp3 文件（如 happy.exp3.json），覆盖 8 个情绪

---

## 🟡 P1 — 重要但不阻塞

### 3. 字幕 / 表情 与 音频时序错位

- **影响**：用户发送消息后：
  1. 字幕在 LLM 流式期间逐字出现（~2-3s）
  2. 表情已经在 SSE 期间切完了
  3. **SSE 结束 → 调 /tts 整段合成 → 等 2-3s → 才开始播放音频**
  
  → 字幕"出完了"和声音"开始"之间有 2-3 秒静默。
- **现状**：前端逻辑是先把 SSE 跑完，拿到 `done.clean_text` 后再调 `/tts`，再 `play()`。
- **建议下一步**：
  - 短期：前端在 SSE 期间**缓存** emotion/text 事件，等音频起播后按节奏回放（"对口型"的预演版）
  - 中期：实现 P1-4 的 TTS 流式后，让音频也能边收边播

### 4. TTS 字节级流式输出

- **影响**：当前 `/tts` 等 edge-tts 把整段 mp3 拼完才返回，~2s 阻塞。
- **现状**：`EdgeTTS.synthesize()` 是同步全量返回 `bytes`，底层其实是 `async for chunk in communicate.stream()` 拼起来的——天然就是流式的，被我们聚合了。
- **建议下一步**：
  - 在 `EdgeTTS` 加 `synthesize_stream(text) -> Iterator[bytes]`
  - 在 `routers/pipeline.py` 加 `/tts/stream` 路由，用 `StreamingResponse(gen(), media_type="audio/mpeg")` 边产边返
  - 前端把 `new Audio(URL.createObjectURL(blob))` 改成消费 stream URL（`<audio>` 直接消费 `audio/mpeg` chunked，不需要 MediaSource）

### 5. 嘴型同步（LipSync）

- **影响**：音频播放时模型嘴部不动，缺少基本的"在说话"反馈。
- **现状**：`LiveroiD_A-Y01.model3.json` 的 `LipSync.Ids` 已经包含 `ParamMouthOpenY` 和 `ParamMouthForm`。
- **建议下一步**：前端用 Web Audio API（`AudioContext.createAnalyser`）从 `<audio>` 元素拿到实时音量包络，每帧 `setParameterValueById('ParamMouthOpenY', vol)` 驱动嘴巴张合。

### 6. 端到端首音时延

- **影响**：用户发送消息 → 沉默 2-3s → 才有声音。
- **依赖**：跟 P1-3、P1-4 强相关——TTS 流式做完后这块自然就解决了。
- **建议下一步**：先做 P1-4。

---

## 🟢 P2 — 可以延后

### 7. 8K 纹理首屏加载慢

- **影响**：`LiveroiD_A-Y01.8192/texture_00.png` 单图 31MB，首次访问 `/live2d` 浏览器要下载 31MB，约 3-5 秒可见模型。
- **建议下一步**：
  - 短期：靠浏览器 304/ETag 缓存，第二次刷新就快了（FastAPI StaticFiles 默认带 ETag）
  - 中期：用工具把纹理重压到 4K 或 2K（视觉损失可接受，因为浏览器渲染时一般也就 1024px 显示）

### 8. ASR 仍是 mock

- **影响**：`/pipeline` 上传任意音频都返回固定占位文本"（模拟转写：来自 N 字节音频的一句话）你好，今天天气不错。"
- **建议下一步**：接入 FunASR / SenseVoice / Whisper 之类的本地或云 ASR，仿照 `DeepSeekLLM` 写一个 `BaseASR` 子类即可。

### 9. 配置修改需重启才生效

- **影响**：`PUT /config/llm` / `PUT /config/persona` 写入 yaml 后，必须重启 uvicorn 才能装配新插件。
- **现状**：`init_plugin_manager()` 只在 lifespan 启动时调用一次，全局单例 `_pm` 不会更新。
- **建议下一步**：
  - 简单做法：写入后调用 `_pm = None` + 下次 `get_pm()` 时重新构造
  - 更彻底：给 PluginManager 加 `reload()` 方法，先 `on_unregister()` 老实例再装配新的

### 10. 文档同步

- **影响**：`docs/PROJECT.md`、`docs/API.md` 写于 filter 插件、Live2D 前端、表情映射加入之前，已经过时。
- **建议下一步**：
  - PROJECT.md 补 filter 插件章节、Live2D 前端章节、目录结构更新
  - API.md 补 `/chat/stream` 新的 emotion/text/done 三事件协议、`/tts` 的 `apply_filter` 参数和 `X-Emotions` 响应头、`/live2d` 页面入口

---

## 推进建议

按这个顺序解决见效最快：

```
P0-2 (映射重排)：肉眼看清 4 个表情后重新分配
   │
   └─ P1-4 (TTS 流式) → 顺手带走 P1-3 时序错位 + P1-6 首音延迟
         │
         └─ P1-5 (嘴型同步) → Demo 体验闭环
```

P2 四项（纹理 / ASR / 配置热重载 / 文档）任何时候都能做，不阻塞主线。
