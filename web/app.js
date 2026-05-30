/* eslint-disable */
// 铃可 Live2D · 前端入口
// 流程：fetch('/chat/stream-tts') → 边收 emotion/text/audio 事件 → 实时播放语音 + 字幕
// 回退方案：fetch('/chat/stream') → 拿到 done.clean_text → fetch('/tts') → 播放 mp3

const MODEL_URL = "/live2d-assets/aya/aya.model3.json";

// 情绪标签 → 表情名映射（对应 aya 模型 exp/ 下的 .exp3.json 文件名）
// 23=脸红 21=爱心眼 18=问号 20=星星眼 22=哭
const EMOTION_TO_EXPRESSION = {
  "害羞": "23",
  "撒娇": "23",
  "开心": "21",
  "平静": null,     // 清除表情，恢复默认
  "疑惑": "18",
  "安慰": "23",
  "关心": "20",
  "惊讶": "20",
};

const $ = (id) => document.getElementById(id);
const stage = $("stage");
const msg = $("msg");
const send = $("send");
const subtitle = $("subtitle");
const emotionEl = $("emotion");
const emotionChip = $("emotion-chip");

// ====== 聊天记忆 ======
const HISTORY_KEY = "ringke.chat.history";
const HISTORY_MAX = 6;          // 最多保留最近 N 轮（user+assistant 各算一条）
const IDLE_SECONDS = 30;        // 空闲多久触发自言自语
const IDLE_JITTER = 10;         // ±抖动秒数

let history = loadHistory();
let idleTimer = null;
let monologueBusy = false;

function loadHistory() {
  try {
    const raw = localStorage.getItem(HISTORY_KEY);
    if (!raw) return [];
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? arr : [];
  } catch {
    return [];
  }
}

function saveHistory() {
  try {
    localStorage.setItem(HISTORY_KEY, JSON.stringify(history));
  } catch (e) {
    console.warn("[history] 持久化失败", e);
  }
}

function pushHistory(role, content, kind = null) {
  if (!content) return;
  const turn = {
    role,
    content,
    ts: Date.now(),
    kind: kind || role,           // user / assistant / monologue
  };
  history.push(turn);
  if (history.length > HISTORY_MAX * 2) {
    history = history.slice(-HISTORY_MAX * 2);
  }
  saveHistory();
  renderHistory();
}

function clearHistory() {
  history = [];
  saveHistory();
  renderHistory();
  console.log("[history] 已清空");
}

// 调试入口：在控制台调用 window.clearHistory()
window.clearHistory = clearHistory;
window.dumpHistory = () => console.table(history);

// ====== 历史面板渲染 ======
const historyPanel = $("history-panel");
const historyList = $("history-list");
const historyToggle = $("history-toggle");
const historyClearBtn = $("history-clear");
const historyCloseBtn = $("history-close");

function fmtTime(ts) {
  if (!ts) return "";
  const d = new Date(ts);
  const today = new Date();
  const sameDay = d.toDateString() === today.toDateString();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  if (sameDay) return `${hh}:${mm}`;
  const M = String(d.getMonth() + 1).padStart(2, "0");
  const D = String(d.getDate()).padStart(2, "0");
  return `${M}-${D} ${hh}:${mm}`;
}

function renderHistory() {
  if (!historyList) return;
  historyList.innerHTML = "";
  for (const turn of history) {
    const div = document.createElement("div");
    const klass = turn.kind === "monologue" ? "monologue" : turn.role;
    div.className = `bubble ${klass}`;
    const ts = document.createElement("span");
    ts.className = "ts";
    const label = turn.kind === "monologue" ? "（自言自语）" : "";
    ts.textContent = `${fmtTime(turn.ts)} ${label}`.trim();
    const body = document.createElement("span");
    body.textContent = turn.content;
    div.appendChild(ts);
    div.appendChild(body);
    historyList.appendChild(div);
  }
  historyList.scrollTop = historyList.scrollHeight;
}

function toggleHistoryPanel(force) {
  const willShow = force !== undefined ? force : historyPanel.hidden;
  historyPanel.hidden = !willShow;
  if (willShow) renderHistory();
}

historyToggle?.addEventListener("click", () => toggleHistoryPanel());
historyCloseBtn?.addEventListener("click", () => toggleHistoryPanel(false));
historyClearBtn?.addEventListener("click", () => {
  if (confirm("确定清空全部对话历史吗？")) clearHistory();
});

// 发给后端时只保留 role/content（去掉 ts/kind 等本地字段）
function historyForServer() {
  return history.map(({ role, content }) => ({ role, content }));
}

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
  else if (expName === null) resetExpression();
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
    body: JSON.stringify({ message, history: historyForServer() }),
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

function base64ToBlob(b64, mimeType) {
  const bin = atob(b64);
  const buf = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
  return new Blob([buf], { type: mimeType || "audio/wav" });
}

function playAudio(blob) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    let audioCtx = null;
    let animFrameId = null;

    const cleanup = () => {
      if (animFrameId) cancelAnimationFrame(animFrameId);
      if (audioCtx) audioCtx.close().catch(() => {});
      URL.revokeObjectURL(url);
      // 复位口型
      live2dModel?.internalModel?.coreModel?.setParameterValueById("ParamMouthOpenY", 0);
    };

    // 在 play 之前创建 AudioContext + AnalyserNode，避开 createMediaElementSource 的限制
    try {
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const source = audioCtx.createMediaElementSource(audio);
      const analyser = audioCtx.createAnalyser();
      analyser.fftSize = 512;
      analyser.smoothingTimeConstant = 0.4;
      source.connect(analyser);
      analyser.connect(audioCtx.destination);

      const dataArray = new Uint8Array(analyser.fftSize);

      const tick = () => {
        analyser.getByteTimeDomainData(dataArray);
        // 计算 RMS 音量
        let sumSq = 0;
        for (let i = 0; i < dataArray.length; i++) {
          const v = (dataArray[i] - 128) / 128;
          sumSq += v * v;
        }
        const rms = Math.sqrt(sumSq / dataArray.length);
        // 阈值 + 缩放 → 口型开度 0~1
        const threshold = 0.02;
        const mouth = Math.max(0, Math.min(1, (rms - threshold) * 8));
        live2dModel?.internalModel?.coreModel?.setParameterValueById("ParamMouthOpenY", mouth);
        animFrameId = requestAnimationFrame(tick);
      };
      tick();
    } catch (e) {
      console.warn("[LipSync] AudioContext 初始化失败，口型同步不可用", e);
    }

    audio.addEventListener("ended", () => { cleanup(); resolve(); });
    audio.addEventListener("error", (e) => { cleanup(); reject(e); });
    audio.play().catch((e) => { cleanup(); reject(e); });
  });
}

async function chatStreamTTS(message) {
  const resp = await fetch("/chat/stream-tts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, history: historyForServer() }),
  });
  if (!resp.ok) throw new Error(`/chat/stream-tts HTTP ${resp.status}`);

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let done = null;
  let audioQueue = Promise.resolve();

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
      } else if (payload.type === "audio") {
        const blob = base64ToBlob(payload.data);
        audioQueue = audioQueue.then(() => playAudio(blob));
      } else if (payload.type === "done") {
        done = payload;
      }
    }
  }
  // 等待所有音频播放完毕
  await audioQueue;
  return done;
}

async function handleSend() {
  const text = msg.value.trim();
  if (!text) return;
  cancelIdleTimer();
  send.disabled = true;
  msg.disabled = true;
  resetSubtitle();
  emotionEl.textContent = "…";
  try {
    const done = await chatStreamTTS(text);
    if (!done) throw new Error("流式响应缺少 done 事件");
    pushHistory("user", text);
    pushHistory("assistant", done.clean_text || "");
  } catch (e) {
    console.error(e);
    subtitle.textContent += `\n[出错] ${e.message}`;
  } finally {
    send.disabled = false;
    msg.disabled = false;
    msg.value = "";
    msg.focus();
    scheduleIdleTimer();
  }
}

// ====== 自言自语：空闲触发 ======
function nextIdleDelay() {
  const jitter = (Math.random() * 2 - 1) * IDLE_JITTER;
  return Math.max(5, IDLE_SECONDS + jitter) * 1000;
}

function cancelIdleTimer() {
  if (idleTimer) {
    clearTimeout(idleTimer);
    idleTimer = null;
  }
}

function scheduleIdleTimer() {
  cancelIdleTimer();
  const delay = nextIdleDelay();
  console.log(`[idle] ${(delay / 1000).toFixed(1)}s 后触发自言自语`);
  idleTimer = setTimeout(triggerMonologue, delay);
}

async function triggerMonologue() {
  if (monologueBusy) return;
  if (document.hidden) {
    // 页面不可见就先跳过，等回到前台再排
    scheduleIdleTimer();
    return;
  }
  monologueBusy = true;
  cancelIdleTimer();
  try {
    console.log("[monologue] 触发，history 长度:", history.length);
    resetSubtitle();
    emotionEl.textContent = "…";
    const resp = await fetch("/monologue", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ history: historyForServer(), with_audio: true }),
    });
    if (!resp.ok) throw new Error(`/monologue HTTP ${resp.status}`);
    const data = await resp.json();
    console.log("[monologue] result:", data);

    // UI：表情 + 字幕
    const firstEmotion = (data.emotions || [])[0];
    if (firstEmotion) setEmotion(firstEmotion.tag);
    subtitle.textContent = data.clean_text || "";

    // 加入历史，让连续独白也有上下文
    if (data.clean_text) {
      pushHistory("assistant", data.clean_text, "monologue");
    }

    // 播放音频
    if (data.audio_base64) {
      const bin = atob(data.audio_base64);
      const buf = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
      const blob = new Blob([buf], { type: "audio/mpeg" });
      await playAudio(blob);
    }
  } catch (e) {
    console.error("[monologue] 失败", e);
  } finally {
    monologueBusy = false;
    scheduleIdleTimer();
  }
}

// 仅"明确的用户活跃信号"才重置计时（避免鼠标随便动一下就一直推迟独白）
// - 在输入框打字 / 聚焦输入框
// - 点击页面按钮
function bumpActivity() {
  scheduleIdleTimer();
}
msg.addEventListener("keydown", bumpActivity);
msg.addEventListener("focus", bumpActivity);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) cancelIdleTimer();
  else scheduleIdleTimer();
});

send.addEventListener("click", handleSend);
msg.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.isComposing) handleSend();
});

// ---- Expression 测试面板 ----
const EXPRESSIONS = ["23", "21", "18", "20"];

document.querySelectorAll(".motion-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const v = btn.dataset.motion;
    if (v === "stop") resetExpression();
    else applyExpression(v);
  });
});

// ---- VTube Studio 面部追踪 → Live2D 参数 ----
const VTS_TO_MODEL = {
  "FaceAngleX":    "ParamAngleX",
  "FaceAngleY":    "ParamAngleY",
  "FaceAngleZ":    "ParamAngleZ",
  "EyeOpenLeft":   "ParamEyeLOpen",
  "EyeOpenRight":  "ParamEyeROpen",
  "EyeLeftX":      "ParamEyeBallX",
  "EyeLeftY":      "ParamEyeBallY",
  "EyeRightX":     "ParamEyeBallX",   // 共享 X/Y，取平均由后端做
  "EyeRightY":     "ParamEyeBallY",
  "BrowLeftY":     "ParamBrowLY",
  "BrowRightY":    "ParamBrowRY",
  "Brows":         "ParamBrowLY",     // 共用值
  "MouthSmile":    "ParamMouthForm",
  // 注意：MouthOpen 不使用——口型由 TTS 音频驱动，不走 VTS
};

function initVTSTracking() {
  const vtsSource = new EventSource("/vts/stream");

  vtsSource.onmessage = (e) => {
    if (!live2dModel) return;
    const core = live2dModel.internalModel?.coreModel;
    if (!core) return;

    try {
      const params = JSON.parse(e.data);
      for (const [vtsKey, modelParam] of Object.entries(VTS_TO_MODEL)) {
        const val = params[vtsKey];
        if (val === undefined) continue;

        // 眼部左右取平均
        if (vtsKey === "EyeRightX") {
          const leftVal = params["EyeLeftX"];
          if (leftVal !== undefined) {
            core.setParameterValueById(modelParam, (leftVal + val) / 2);
          }
        } else if (vtsKey === "EyeRightY") {
          const leftVal = params["EyeLeftY"];
          if (leftVal !== undefined) {
            core.setParameterValueById(modelParam, (leftVal + val) / 2);
          }
        } else if (vtsKey === "Brows") {
          core.setParameterValueById("ParamBrowLY", val);
          core.setParameterValueById("ParamBrowRY", val);
        } else {
          core.setParameterValueById(modelParam, val);
        }
      }
    } catch (err) {
      // 解析失败静默跳过
    }
  };

  vtsSource.onerror = () => {
    console.warn("[VTS] 追踪连接断开，5s 后重连...");
    vtsSource.close();
    setTimeout(initVTSTracking, 5000);
  };

  console.log("[VTS] 面部追踪已启动");
}

initVTSTracking();
initLive2D();
renderHistory();
scheduleIdleTimer();
