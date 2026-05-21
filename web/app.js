/* eslint-disable */
// 铃可 Live2D · 前端入口
// 流程：fetch('/chat/stream') → 边收 emotion/text 事件 → 拿到 done.clean_text → fetch('/tts') → 播放 mp3
// 当前阶段：emotion 仅作 UI 切换；尚未驱动 Live2D motion / 参数。

const MODEL_URL = "/live2d-assets/MO.v1.3.3/MO.model3.json";

const $ = (id) => document.getElementById(id);
const stage = $("stage");
const msg = $("msg");
const send = $("send");
const subtitle = $("subtitle");
const emotionEl = $("emotion");
const emotionChip = $("emotion-chip");

let live2dModel = null;
let app = null;

async function initLive2D() {
  app = new PIXI.Application({
    view: stage,
    autoStart: true,
    resizeTo: window,
    backgroundAlpha: 0,
    antialias: true,
  });

  try {
    live2dModel = await PIXI.live2d.Live2DModel.from(MODEL_URL);
  } catch (e) {
    console.error("[Live2D] 模型加载失败", e);
    subtitle.textContent = "Live2D 模型加载失败，详情看控制台。";
    return;
  }

  // 关闭鼠标跟随：focus controller 仍存在，但只盯着固定点（屏幕中央正前方）
  live2dModel.autoInteract = false;
  if (live2dModel.internalModel && live2dModel.internalModel.focusController) {
    live2dModel.internalModel.focusController.focus(0, 0, true);
  }

  app.stage.addChild(live2dModel);
  positionModel();
  window.addEventListener("resize", positionModel);
  console.log("[Live2D] 模型已加载", live2dModel);
}

function positionModel() {
  if (!live2dModel || !app) return;
  // 让模型适配窗口高度的 80%，水平居中略偏上
  const scale = (window.innerHeight * 0.85) / live2dModel.height;
  live2dModel.scale.set(scale);
  live2dModel.x = window.innerWidth / 2 - live2dModel.width / 2;
  live2dModel.y = window.innerHeight * 0.05;
}

function setEmotion(tag) {
  emotionEl.textContent = tag;
  emotionChip.classList.remove("pulse");
  // 强制 reflow 让动画重放
  void emotionChip.offsetWidth;
  emotionChip.classList.add("pulse");
  console.log("[emotion]", tag);
  // TODO: 这里以后接 motion 或 ParamXxx
}

function appendSubtitle(delta) {
  subtitle.textContent += delta;
}

function resetSubtitle() {
  subtitle.textContent = "";
}

async function chatStream(message) {
  const resp = await fetch("/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message }),
  });
  if (!resp.ok) throw new Error(`/chat/stream HTTP ${resp.status}`);

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let done = null;

  while (true) {
    const { value, done: streamDone } = await reader.read();
    if (streamDone) break;
    buffer += decoder.decode(value, { stream: true });

    let idx;
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const event = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      if (!event.startsWith("data:")) continue;
      const payload = JSON.parse(event.slice(5).trim());
      if (payload.type === "emotion") {
        setEmotion(payload.tag);
      } else if (payload.type === "text") {
        appendSubtitle(payload.delta);
      } else if (payload.type === "done") {
        done = payload;
      }
    }
  }
  return done; // {reply, clean_text, emotions}
}

async function synthesize(text) {
  const resp = await fetch("/tts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    // 文本已经被 SSE 走过一遍 filter，这里直接喂 clean_text，不再 filter
    body: JSON.stringify({ text, apply_filter: false }),
  });
  if (!resp.ok) throw new Error(`/tts HTTP ${resp.status}`);
  return await resp.blob();
}

function playAudio(blob) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    audio.addEventListener("ended", () => {
      URL.revokeObjectURL(url);
      resolve();
    });
    audio.addEventListener("error", (e) => {
      URL.revokeObjectURL(url);
      reject(e);
    });
    audio.play().catch(reject);
  });
}

async function handleSend() {
  const text = msg.value.trim();
  if (!text) return;
  send.disabled = true;
  msg.disabled = true;
  resetSubtitle();
  emotionEl.textContent = "…";
  try {
    const done = await chatStream(text);
    if (!done) throw new Error("流式响应缺少 done 事件");
    // 拿到完整 clean_text 后合成并播放
    const blob = await synthesize(done.clean_text);
    await playAudio(blob);
  } catch (e) {
    console.error(e);
    subtitle.textContent += `\n[出错] ${e.message}`;
  } finally {
    send.disabled = false;
    msg.disabled = false;
    msg.value = "";
    msg.focus();
  }
}

send.addEventListener("click", handleSend);
msg.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing) handleSend();
});

// ---- Motion 测试面板 ----
const MOTION_BASE = "/live2d-assets/MO.v1.3.3/motion";
const motionCache = new Map();

async function loadMotion(idx) {
  if (motionCache.has(idx)) return motionCache.get(idx);
  const resp = await fetch(`${MOTION_BASE}/${idx}.motion3.json`);
  if (!resp.ok) throw new Error(`motion ${idx} HTTP ${resp.status}`);
  const json = await resp.json();
  motionCache.set(idx, json);
  return json;
}

async function playMotion(idx) {
  if (!live2dModel) return;
  try {
    const json = await loadMotion(idx);
    // 用 pixi-live2d-display 内部的 motionManager.startMotion 直接喂 motion 数据
    // 兼容：不同版本 API 名略有差异
    const mm = live2dModel.internalModel.motionManager;
    // 优先用底层 motion factory 自己构造 CubismMotion 再 startMotion
    const Core = window.Live2DCubismFramework || window.Live2DCubismCore;
    // 直接走 pixi-live2d-display 的快捷入口：把 motion JSON 转成 motion 实例
    const motion = mm.motionFactory
      ? mm.motionFactory.create(json)
      : (mm._cubismMotionFactory && mm._cubismMotionFactory.create(json));
    if (motion && mm.startMotion) {
      mm.startMotion(motion);
    } else if (mm._startMotion) {
      mm._startMotion(motion);
    } else {
      throw new Error("找不到 motionManager.startMotion");
    }
    console.log("[motion]", idx, "started");
  } catch (e) {
    console.error("[motion] 播放失败", e);
  }
}

function stopAllMotions() {
  if (!live2dModel) return;
  const mm = live2dModel.internalModel.motionManager;
  if (mm.stopAllMotions) mm.stopAllMotions();
  console.log("[motion] stop");
}

document.querySelectorAll(".motion-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const v = btn.dataset.motion;
    if (v === "stop") stopAllMotions();
    else playMotion(v);
  });
});

initLive2D();
