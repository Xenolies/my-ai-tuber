/* eslint-disable */
// 铃可 Live2D · 前端入口
// 流程：fetch('/chat/stream') → 边收 emotion/text 事件 → 拿到 done.clean_text → fetch('/tts') → 播放 mp3
// 当前阶段：emotion 仅作 UI 切换；尚未驱动 Live2D motion / 参数。

const MODEL_URL = "/live2d-assets/LiveroiD_A-Y01/LiveroiD_A-Y01.model3.json";

// 情绪标签 → 表情名映射（4 表情覆盖 8 情绪，剩余复用最接近的）
const EMOTION_TO_EXPRESSION = {
  "害羞": "blush",
  "撒娇": "blush",
  "开心": "blush",
  "平静": "cool",
  "疑惑": "worried",
  "安慰": "worried",
  "关心": "browLink",
  "惊讶": "browLink",
};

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

  // 切换表情
  const expName = EMOTION_TO_EXPRESSION[tag];
  if (expName) applyExpression(expName);
}

function applyExpression(name) {
  if (!live2dModel) return;
  const mgr = live2dModel.internalModel.motionManager.expressionManager;
  if (!mgr) {
    console.warn("[expression] expressionManager 不存在");
    return;
  }
  // pixi-live2d-display 0.4.x：用 setExpression(name|index|null)
  const fn = live2dModel.setExpression
    ? live2dModel.setExpression.bind(live2dModel)
    : (n) => mgr.setExpression(n);
  Promise.resolve(fn(name))
    .then((ok) => console.log("[expression]", name, "ok?", ok, "defs:", mgr.definitions?.map((d) => d.Name)))
    .catch((e) => console.warn("[expression] 切换失败", name, e));
}

function resetExpression() {
  if (!live2dModel) return;
  const mgr = live2dModel.internalModel.motionManager.expressionManager;
  if (!mgr) return;
  try {
    // 0.4.x：传 -1 或 null 复位（实测传 -1 更稳）
    if (typeof mgr.resetExpression === "function") {
      mgr.resetExpression();
    } else if (live2dModel.setExpression) {
      live2dModel.setExpression(-1);
    }
    console.log("[expression] 已清除");
  } catch (e) {
    console.warn(e);
  }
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

// ---- Expression 测试面板 ----
const EXPRESSIONS = ["blush", "browLink", "cool", "worried"];

document.querySelectorAll(".motion-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const v = btn.dataset.motion;
    if (v === "stop") resetExpression();
    else applyExpression(v);
  });
});

initLive2D();
