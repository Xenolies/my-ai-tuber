/* eslint-disable */
// 管理后台前端逻辑（Material Design 版本）
//   - 直播：启动/停止/状态轮询 + 监控指标
//   - 插件 / LLM / 人设：懒加载，切到对应 tab 才请求
//   - 全部用 textContent 渲染用户内容，避免弹幕里的 HTML 被解释

const $ = (id) => document.getElementById(id);

// ====================================================================
// 通用工具
// ====================================================================

function setStatus(el, msg, kind) {
  el.textContent = msg || "";
  const color = kind === "ok" ? "text-green-600" : kind === "err" ? "text-red-500" : kind === "warn" ? "text-amber-500" : "";
  el.className = "text-sm min-h-[20px] " + color;
}

function setMetric(el, text, kind) {
  el.textContent = text;
  const color = kind === "ok" ? "text-green-600" : kind === "err" ? "text-red-500" : kind === "warn" ? "text-amber-500" : "text-gray-900";
  el.className = "text-base font-semibold tracking-tight " + color;
}

async function jsonFetch(url, init, timeoutMs = 30000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  let resp;
  try {
    resp = await fetch(url, { ...(init || {}), signal: ctrl.signal });
  } catch (e) {
    if (e && e.name === "AbortError") {
      throw new Error(`请求超时（${timeoutMs / 1000}s）：${url}`);
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
  const text = await resp.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (_) {}
  if (!resp.ok) {
    let detail = text || resp.statusText;
    if (data && data.detail !== undefined) {
      const d = data.detail;
      if (Array.isArray(d)) {
        detail = d.map((it) => {
          const loc = Array.isArray(it.loc) ? it.loc.join(".") : "";
          return `${loc}: ${it.msg || it.type || JSON.stringify(it)}`;
        }).join("; ");
      } else if (typeof d === "string") {
        detail = d;
      } else {
        detail = JSON.stringify(d);
      }
    }
    throw new Error(`${resp.status} ${detail}`);
  }
  return data;
}

function lockBtn(btn) {
  if (!btn) return () => {};
  const original = btn.textContent;
  btn.classList.add("opacity-40", "pointer-events-none");
  btn.disabled = true;
  return () => {
    btn.classList.remove("opacity-40", "pointer-events-none");
    btn.disabled = false;
    btn.textContent = original;
  };
}

/** Material Snackbar 风格 Toast */
function showToast(msg, type) {
  type = type || "ok";
  const container = $("toast-container");
  if (!container) return;
  const el = document.createElement("div");
  const bg = type === "ok" ? "bg-gray-900" : type === "err" ? "bg-red-600" : "bg-amber-600";
  el.className = `toast-enter px-5 py-3 rounded-btn text-sm font-medium text-white shadow-e3 flex items-center gap-2 ${bg}`;
  // 添加小图标
  const icon = document.createElement("span");
  icon.className = "material-symbols-outlined text-lg";
  icon.textContent = type === "ok" ? "check_circle" : type === "err" ? "error" : "warning";
  el.appendChild(icon);
  el.appendChild(document.createTextNode(msg));
  container.appendChild(el);
  setTimeout(() => {
    el.classList.add("toast-leave");
    el.addEventListener("animationend", () => el.remove());
  }, 3500);
}

function createEntryLi(parts) {
  const li = document.createElement("li");
  li.className = "px-5 py-3 flex items-center gap-3 text-sm";
  parts.forEach((p) => {
    if (typeof p === "string") {
      const span = document.createElement("span");
      span.textContent = p;
      li.appendChild(span);
    } else if (p instanceof Node) {
      li.appendChild(p);
    }
  });
  return li;
}

function makeDot() {
  const dot = document.createElement("span");
  dot.className = "w-2.5 h-2.5 rounded-full bg-green-500 shrink-0";
  return dot;
}

function makeSpan(cls, text) {
  const s = document.createElement("span");
  s.className = cls;
  s.textContent = text == null ? "" : String(text);
  return s;
}

const ROLE_LABELS = { admin: "管理员", guard: "舰长", sc: "SC" };
const ROLE_COLORS = {
  admin: "bg-amber-100 text-amber-700",
  guard: "bg-red-100 text-red-700",
  sc: "bg-purple-100 text-purple-700",
};
function makeRoleChip(role) {
  if (!role || role === "user") return null;
  const label = ROLE_LABELS[role];
  if (!label) return null;
  return makeSpan(`text-xs px-2 py-0.5 rounded-chip font-medium shrink-0 ${ROLE_COLORS[role] || ""}`, label);
}

// ====================================================================
// Tab 切换
// ====================================================================

const tabLoaded = new Set();
const TAB_LOADERS = {
  live: () => reloadLiveTab(),
  plugins: () => loadPlugins(),
  llm: () => loadLLM(),
  persona: () => loadPersona(),
  memory: () => loadMemory(),
};

function activateTab(name) {
  document.querySelectorAll(".tab").forEach((b) => {
    const isActive = b.dataset.tab === name;
    b.classList.toggle("border-primary-600", isActive);
    b.classList.toggle("text-primary-600", isActive);
    b.classList.toggle("border-transparent", !isActive);
    b.classList.toggle("text-gray-500", !isActive);
  });
  document.querySelectorAll(".panel").forEach((p) => {
    const show = p.id === `panel-${name}`;
    p.classList.toggle("hidden", !show);
    p.classList.toggle("block", show);
  });
  if (!tabLoaded.has(name)) {
    tabLoaded.add(name);
    const loader = TAB_LOADERS[name];
    if (loader) loader();
  }
}

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => activateTab(btn.dataset.tab));
});

function currentTab() {
  const active = document.querySelector(".tab.border-primary-600");
  return active ? active.dataset.tab : null;
}

// ====================================================================
// 直播
// ====================================================================

let liveProtectUntil = 0;

async function loadLive(silent) {
  const status = $("status-live");
  if (!silent) setStatus(status, "加载中…", "");
  try {
    const data = await jsonFetch("/live/status");
    renderLive(data);
    if (Date.now() >= liveProtectUntil) {
      setStatus(status, data.running ? `运行中（${data.source}）` : "已停止", data.running ? "ok" : "");
    }
  } catch (e) {
    if (Date.now() >= liveProtectUntil) {
      setStatus(status, `加载失败：${e.message}`, "err");
    }
  }
}

function renderLive(data) {
  setMetric($("metric-running"), data.running ? "运行中" : "已停止", data.running ? "ok" : "");
  setMetric($("metric-source"), data.source || "——");

  const last = data.last_reply;
  const emotions = (last && last.emotions) || [];
  if (emotions.length) {
    const tags = emotions.map((e) => e.tag).filter(Boolean);
    setMetric($("metric-emotion"), tags[tags.length - 1] || "——");
  } else {
    setMetric($("metric-emotion"), "——");
  }

  setMetric($("metric-monologue"), data.monologue_running ? "运行中" : "已停止", data.monologue_running ? "ok" : "");

  const qs = data.queue_size ?? 0;
  const qKind = qs > 50 ? "err" : qs > 10 ? "warn" : "";
  setMetric($("metric-queue"), String(qs), qKind);

  const caps = [];
  if (data.asr_available) caps.push("ASR");
  if (data.danmaku_available) caps.push("弹幕");
  setMetric($("metric-capability"), caps.length ? caps.join(" / ") : "无", caps.length ? "" : "warn");

  // 最近输入
  const inputsEl = $("live-inputs");
  inputsEl.replaceChildren();
  const inputs = data.recent_inputs || [];
  if (!inputs.length) {
    const li = document.createElement("li");
    li.className = "text-gray-400 italic text-sm text-center py-8";
    li.textContent = "尚无";
    inputsEl.appendChild(li);
  } else {
    inputs.slice().reverse().forEach((it) => {
      const isDanmaku = it.source === "danmaku";
      const sCls = isDanmaku
        ? "text-xs px-2 py-0.5 rounded-chip font-medium shrink-0 bg-primary-100 text-primary-600"
        : "text-xs px-2 py-0.5 rounded-chip font-medium shrink-0 bg-blue-100 text-blue-600";
      const parts = [makeSpan(sCls, isDanmaku ? "弹幕" : "语音")];
      const rc = makeRoleChip(it.role);
      if (rc) parts.push(rc);
      parts.push(makeSpan("text-gray-400 text-sm shrink-0", it.user || ""));
      parts.push(makeSpan("text-gray-800 text-sm break-all", it.text || ""));
      inputsEl.appendChild(createEntryLi(parts));
    });
  }

  // 上一条回复
  const replyEl = $("live-last-reply");
  replyEl.replaceChildren();
  if (!last) {
    const p = document.createElement("p");
    p.className = "text-gray-400 italic m-0";
    p.textContent = "尚无";
    replyEl.appendChild(p);
  } else {
    const input = (last.input && last.input.text) || "";
    const reply = last.clean_text || "";

    const inputLine = document.createElement("div");
    inputLine.className = "text-gray-400 mb-2 break-all text-sm";
    inputLine.appendChild(makeSpan("text-xs text-gray-400 mr-2 font-medium", "输入"));
    inputLine.appendChild(document.createTextNode(input));
    replyEl.appendChild(inputLine);

    const replyLine = document.createElement("div");
    replyLine.className = "text-gray-800 break-all text-sm";
    replyLine.appendChild(makeSpan("text-xs text-gray-400 mr-2 font-medium", "回复"));
    replyLine.appendChild(document.createTextNode(reply));
    replyEl.appendChild(replyLine);
  }
}

async function startLive() {
  const status = $("status-live");
  const btn = $("btn-start-live");
  const source = $("live-source").value || null;
  const unlock = lockBtn(btn);
  setStatus(status, "启动中…", "");
  liveProtectUntil = Date.now() + 2000;
  try {
    const data = await jsonFetch("/live/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source }),
    });
    renderLive(data);
    setStatus(status, `运行中（${data.source}）`, "ok");
  } catch (e) {
    setStatus(status, `启动失败：${e.message}`, "err");
  } finally {
    unlock();
    liveProtectUntil = Date.now() + 1500;
  }
}

async function stopLive() {
  const status = $("status-live");
  const btn = $("btn-stop-live");
  const unlock = lockBtn(btn);
  setStatus(status, "停止中…", "");
  liveProtectUntil = Date.now() + 2000;
  try {
    const data = await jsonFetch("/live/stop", { method: "POST" });
    renderLive(data);
    setStatus(status, "已停止", "");
  } catch (e) {
    setStatus(status, `停止失败：${e.message}`, "err");
  } finally {
    unlock();
    liveProtectUntil = Date.now() + 1500;
  }
}

$("btn-reload-live").addEventListener("click", () => reloadLiveTab());
$("btn-start-live").addEventListener("click", startLive);
$("btn-stop-live").addEventListener("click", stopLive);

async function monoAction(action) {
  const btn = $(action === "start" ? "btn-mono-start" : "btn-mono-stop");
  const unlock = lockBtn(btn);
  try {
    const data = await jsonFetch(`/monologue/${action}`, { method: "POST" });
    setMetric($("metric-monologue"), data.monologue_running ? "运行中" : "已停止", data.monologue_running ? "ok" : "");
  } catch (e) {
    setStatus($("status-live"), `自言自语${action === "start" ? "启动" : "停止"}失败：${e.message}`, "err");
  } finally {
    unlock();
  }
}

$("btn-mono-start").addEventListener("click", () => monoAction("start"));
$("btn-mono-stop").addEventListener("click", () => monoAction("stop"));

async function injectText() {
  const input = $("inject-input");
  const text = input.value.trim();
  if (!text) return;
  const btn = $("btn-inject");
  const unlock = lockBtn(btn);
  try {
    await jsonFetch("/live/inject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    input.value = "";
    showToast("已发送", "ok");
    setTimeout(() => loadLive(true), 2000);
  } catch (e) {
    showToast(`发送失败：${e.message}`, "err");
  } finally {
    unlock();
  }
}

$("btn-inject").addEventListener("click", injectText);
$("inject-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") injectText();
});

setInterval(() => {
  if (document.hidden) return;
  if (currentTab() !== "live") return;
  loadLive(true);
}, 3000);

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && currentTab() === "live") loadLive(true);
});

// ====================================================================
// 插件列表
// ====================================================================

async function loadPlugins() {
  const list = $("plugin-list");
  list.replaceChildren();
  list.innerHTML = '<p class="text-sm text-gray-400 italic text-center py-10">加载中…</p>';
  try {
    const data = await jsonFetch("/plugins");
    const names = (data && data.plugins) || [];
    list.replaceChildren();
    if (!names.length) {
      list.innerHTML = '<p class="text-sm text-gray-400 italic text-center py-10">没有已注册的插件</p>';
      return;
    }
    const groups = {};
    names.forEach((n) => {
      const kind = n.includes(".") ? n.split(".")[0] : "other";
      if (!groups[kind]) groups[kind] = [];
      groups[kind].push(n);
    });
    Object.entries(groups).forEach(([kind, plugins]) => {
      const title = document.createElement("div");
      title.className = "text-xs font-semibold text-gray-400 uppercase tracking-wide mt-5 mb-2 first:mt-0";
      title.textContent = kind.toUpperCase();
      list.appendChild(title);
      const grid = document.createElement("div");
      grid.className = "grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3";
      plugins.forEach((name) => {
        const card = document.createElement("div");
        card.className = "bg-surface rounded-card shadow-e1 p-4 flex items-center gap-3 md-hover";
        card.innerHTML = `<span class="w-2.5 h-2.5 rounded-full bg-green-500 shrink-0"></span><span class="text-sm font-semibold text-gray-800">${name}</span><span class="text-xs text-gray-400 ml-auto bg-surface-100 px-2 py-0.5 rounded-chip">${kind}</span>`;
        grid.appendChild(card);
      });
      list.appendChild(grid);
    });
  } catch (e) {
    list.replaceChildren();
    list.innerHTML = `<p class="text-sm text-gray-400 italic text-center py-10">加载失败：${e.message}</p>`;
  }
}

$("btn-reload-plugins").addEventListener("click", loadPlugins);

// ====================================================================
// LLM 配置
// ====================================================================

async function loadLLM() {
  const status = $("status-llm");
  setStatus(status, "加载中…", "");
  try {
    const data = await jsonFetch("/config/llm");
    fillForm($("form-llm"), data);
    setStatus(status, "已加载", "ok");
  } catch (e) {
    setStatus(status, `加载失败：${e.message}`, "err");
  }
}

async function saveLLM() {
  const status = $("status-llm");
  const btn = $("btn-save-llm");
  const unlock = lockBtn(btn);
  setStatus(status, "保存中…", "");
  try {
    const payload = readForm($("form-llm"), [
      { name: "api_base", type: "string" },
      { name: "api_key", type: "string" },
      { name: "model", type: "string" },
    ]);
    await jsonFetch("/config/llm", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    setStatus(status, "已保存（重启服务后生效）", "ok");
  } catch (e) {
    setStatus(status, `保存失败：${e.message}`, "err");
  } finally {
    unlock();
  }
}

$("btn-reload-llm").addEventListener("click", loadLLM);
$("btn-save-llm").addEventListener("click", saveLLM);

// API Key 密码框切换
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-target]");
  if (!btn) return;
  const targetName = btn.dataset.target;
  const form = btn.closest("form");
  if (!form) return;
  const input = form.elements[targetName];
  if (!input || input.type !== "password") return;
  input.type = "text";
  const revert = () => { input.type = "password"; document.removeEventListener("blur", revert, true); };
  input.focus();
  input.addEventListener("blur", revert, { once: true });
});

// ====================================================================
// 人设配置
// ====================================================================

async function loadPersona() {
  const status = $("status-persona");
  setStatus(status, "加载中…", "");
  try {
    const data = await jsonFetch("/config/persona");
    $("persona-editor").value = JSON.stringify(data, null, 2);
    setStatus(status, "已加载", "ok");
  } catch (e) {
    setStatus(status, `加载失败：${e.message}`, "err");
  }
}

async function savePersona() {
  const status = $("status-persona");
  const btn = $("btn-save-persona");
  const unlock = lockBtn(btn);
  setStatus(status, "保存中…", "");
  try {
    const raw = $("persona-editor").value.trim();
    if (!raw) throw new Error("内容不能为空");
    const data = JSON.parse(raw);
    await jsonFetch("/config/persona", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    setStatus(status, "已保存（重启服务后生效）", "ok");
  } catch (e) {
    const msg = e instanceof SyntaxError ? `JSON 格式错误：${e.message}` : e.message;
    setStatus(status, `保存失败：${msg}`, "err");
  } finally {
    unlock();
  }
}

function formatPersona() {
  const editor = $("persona-editor");
  try {
    const data = JSON.parse(editor.value);
    editor.value = JSON.stringify(data, null, 2);
    setStatus($("status-persona"), "已格式化", "ok");
  } catch (e) {
    setStatus($("status-persona"), `JSON 格式错误：${e.message}`, "err");
  }
}

$("btn-reload-persona").addEventListener("click", loadPersona);
$("btn-save-persona").addEventListener("click", savePersona);
$("btn-format-persona").addEventListener("click", formatPersona);

// ====================================================================
// 配置卡片读写
// ====================================================================

function fillForm(form, data) {
  Object.entries(data).forEach(([k, v]) => {
    const el = form.elements[k];
    if (!el) return;
    if (el.tagName === "SELECT") {
      el.value = String(v);
    } else if (el.type === "checkbox") {
      el.checked = !!v;
    } else {
      el.value = v == null ? "" : String(v);
    }
  });
}

function readForm(form, fields) {
  const out = {};
  fields.forEach(({ name, type }) => {
    const el = form.elements[name];
    if (!el) { out[name] = null; return; }
    const raw = el.value;
    if (type === "nullable-string") {
      out[name] = raw ? raw : null;
    } else if (type === "number") {
      const n = Number(raw);
      out[name] = Number.isFinite(n) ? n : null;
    } else {
      out[name] = raw;
    }
  });
  return out;
}

async function reloadConfig(name) {
  const status = $(`status-${name === "live" ? "live-cfg" : name}`);
  setStatus(status, "加载中…", "");
  try {
    if (name === "danmaku") {
      const data = await jsonFetch("/config/danmaku");
      const uids = Array.isArray(data.admin_uids) ? data.admin_uids.join(", ") : "";
      fillForm($("form-danmaku"), { ...data, admin_uids: uids });
    } else if (name === "live") {
      const data = await jsonFetch("/config/live");
      const sel = $("sel-audio-output");
      if (sel && sel.options.length <= 1) {
        try {
          const devData = await jsonFetch("/devices/audio");
          const outputs = devData.outputs || [];
          outputs.forEach((d) => {
            const opt = document.createElement("option");
            opt.value = String(d.index);
            opt.textContent = `[${d.index}] ${d.name} (${d.hostapi})`;
            if (d.is_default) opt.textContent += " ★";
            sel.appendChild(opt);
          });
        } catch (_) {}
      }
      if (sel && data.audio_output_device != null) {
        sel.value = String(data.audio_output_device);
      }
    } else if (name === "monologue") {
      const data = await jsonFetch("/config/monologue");
      fillForm($("form-monologue"), {
        enabled: data.enabled ? "true" : "false",
        idle_seconds: data.idle_seconds,
        jitter_seconds: data.jitter_seconds,
        history_size: data.history_size,
      });
    } else if (name === "memory") {
      const data = await jsonFetch("/config/memory");
      fillForm($("form-memory"), {
        enabled: data.enabled ? "true" : "false",
        history_turns: data.history_turns,
        recall_top_k: data.recall_top_k,
        recall_threshold: data.recall_threshold,
        recall_max_chars: data.recall_max_chars,
        recall_refresh_on_turn: data.recall_refresh_on_turn ? "true" : "false",
        auto_pick_enabled: data.auto_pick_enabled ? "true" : "false",
        data_dir: data.data_dir || "data/memory",
        l2_compress_after_turns: data.l2_compress_after_turns ?? 20,
        l2_promotion_min_age_days: data.l2_promotion_min_age_days ?? 1.0,
      });
    } else if (name === "motion") {
      const data = await jsonFetch("/config/motion");
      fillForm($("form-motion"), {
        api_base: data.api_base,
        api_key: data.api_key,
        model: data.model,
        timeout: data.timeout,
      });
    } else if (name === "asr") {
      const data = await jsonFetch("/config/asr");
      const form = $("form-asr");
      form.elements.impl.value = data.impl || "mock";
      if (data.params) fillForm(form, data.params);
      toggleWhisperParams();
    }
    setStatus(status, "已加载", "ok");
  } catch (e) {
    setStatus(status, `加载失败：${e.message}`, "err");
  }
}

async function saveConfig(name, btn) {
  const statusId = name === "live" ? "live-cfg" : name;
  const status = $(`status-${statusId}`);
  const unlock = lockBtn(btn);
  setStatus(status, "保存中…", "");
  try {
    let url, payload;
    if (name === "danmaku") {
      const form = $("form-danmaku");
      payload = readForm(form, [
        { name: "room_id", type: "number" },
        { name: "sessdata", type: "string" },
      ]);
      payload.room_id = payload.room_id || 0;
      payload.sessdata = payload.sessdata || "";
      const rawUids = form.elements.admin_uids ? form.elements.admin_uids.value : "";
      payload.admin_uids = rawUids
        .split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean)
        .map((s) => Number(s)).filter((n) => Number.isFinite(n) && n > 0);
      url = "/config/danmaku";
    } else if (name === "live") {
      payload = readForm($("form-live-cfg"), [{ name: "audio_output_device", type: "nullable-string" }]);
      url = "/config/live";
    } else if (name === "monologue") {
      const form = $("form-monologue");
      payload = readForm(form, [
        { name: "idle_seconds", type: "number" },
        { name: "jitter_seconds", type: "number" },
        { name: "history_size", type: "number" },
      ]);
      payload.enabled = form.elements.enabled.value === "true";
      url = "/config/monologue";
    } else if (name === "memory") {
      const form = $("form-memory");
      payload = readForm(form, [
        { name: "history_turns", type: "number" },
        { name: "recall_top_k", type: "number" },
        { name: "recall_threshold", type: "number" },
        { name: "recall_max_chars", type: "number" },
        { name: "data_dir", type: "string" },
        { name: "l2_compress_after_turns", type: "number" },
        { name: "l2_promotion_min_age_days", type: "number" },
      ]);
      payload.enabled = form.elements.enabled.value === "true";
      payload.recall_refresh_on_turn = form.elements.recall_refresh_on_turn.value === "true";
      payload.auto_pick_enabled = form.elements.auto_pick_enabled.value === "true";
      url = "/config/memory";
    } else if (name === "motion") {
      payload = readForm($("form-motion"), [
        { name: "api_base", type: "string" },
        { name: "api_key", type: "string" },
        { name: "model", type: "string" },
        { name: "timeout", type: "number" },
      ]);
      url = "/config/motion";
    } else {
      const form = $("form-asr");
      const impl = form.elements.impl.value || "mock";
      let params = null;
      if (impl === "whisper") {
        params = readForm(form, [
          { name: "model_size", type: "string" }, { name: "device", type: "string" },
          { name: "compute_type", type: "string" }, { name: "language", type: "string" },
          { name: "input_device", type: "nullable-string" },
          { name: "vad_aggressiveness", type: "number" }, { name: "silence_ms", type: "number" },
          { name: "min_speech_ms", type: "number" }, { name: "model_repo", type: "string" },
          { name: "model_path", type: "nullable-string" }, { name: "cache_dir", type: "nullable-string" },
        ]);
      }
      payload = { impl, params };
      url = "/config/asr";
    }
    await jsonFetch(url, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    setStatus(status, "已保存（重启服务后生效）", "ok");
  } catch (e) {
    setStatus(status, `保存失败：${e.message}`, "err");
  } finally {
    unlock();
  }
}

function toggleWhisperParams() {
  $("asr-whisper-params").hidden = $("form-asr").elements.impl.value !== "whisper";
}

document.querySelectorAll("[data-cfg]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const name = btn.dataset.cfg;
    const act = btn.dataset.act;
    if (act === "reload") reloadConfig(name);
    else if (act === "save") saveConfig(name, btn);
  });
});

$("form-asr").elements.impl.addEventListener("change", toggleWhisperParams);

async function reloadLiveTab() {
  await loadLive(false);
  reloadConfig("danmaku");
  reloadConfig("live");
  reloadConfig("monologue");
  reloadConfig("memory");
  reloadConfig("asr");
}
TAB_LOADERS.live = reloadLiveTab;

// ====================================================================
// 记忆管理
// ====================================================================

const KIND_LABELS = { turn: "对话", manual: "手动", auto_pick: "自动" };
const KIND_COLORS = {
  turn: "bg-green-100 text-green-700",
  manual: "bg-orange-100 text-orange-700",
  auto_pick: "bg-blue-100 text-blue-700",
};
let _currentQuery = null;

function formatTs(ts) {
  if (!ts) return "";
  const d = new Date(Number(ts) * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function makeMemoryHintRow(text) {
  const tr = document.createElement("tr");
  const td = document.createElement("td");
  td.colSpan = 6;
  td.className = "text-center text-gray-400 italic py-10";
  td.textContent = text;
  tr.appendChild(td);
  return tr;
}

function showMemoryHint(text) {
  $("memory-tbody").replaceChildren(makeMemoryHintRow(text));
}

async function loadMemory() {
  _currentQuery = null;
  const input = $("memory-search-input");
  if (input) input.value = "";
  showMemoryHint("加载中…");
  setStatus($("status-memory-mgmt"), "", "");
  try {
    const [data, stats] = await Promise.all([
      jsonFetch("/memory/recent?limit=200"),
      jsonFetch("/memory/stats").catch(() => null),
    ]);
    renderMemoryStats(stats, data || []);
    renderMemoryTable(data || []);
    setStatus($("status-memory-mgmt"), `共 ${(data || []).length} 条`, "ok");
  } catch (e) {
    setStatus($("status-memory-mgmt"), `加载失败：${e.message}`, "err");
    showMemoryHint("加载失败");
  }
}

function renderMemoryStats(stats, rows) {
  const el = $("memory-stats");
  if (!el) return;
  el.innerHTML = "";
  const addStat = (label, value) => {
    const item = document.createElement("span");
    item.className = "text-xs text-gray-600 bg-surface rounded-chip shadow-e1 px-3 py-1.5 font-medium";
    item.innerHTML = `${label} <strong class="text-primary-600 font-semibold ml-1">${value}</strong>`;
    el.appendChild(item);
  };

  if (stats && stats.enabled !== undefined) {
    addStat("L2·turns", stats.l2_turns ?? 0);
    addStat("L2·facts", stats.l2_facts ?? 0);
    addStat("L2·events", stats.l2_events ?? 0);
    addStat("L2·archived", stats.l2_archived ?? 0);
    addStat("L2·待压缩", stats.l2_uncompressed ?? 0);
    addStat("L3·cache", stats.l3_cache_hits ?? 0);
    return;
  }

  const total = rows.length;
  const counts = {};
  rows.forEach((r) => { counts[r.kind] = (counts[r.kind] || 0) + 1; });
  addStat("L3 总计", total);
  Object.entries(KIND_LABELS).forEach(([k, label]) => {
    if (counts[k]) addStat(label, counts[k]);
  });
}

async function refreshMemoryView() {
  if (_currentQuery) return searchMemory(_currentQuery);
  return loadMemory();
}

function buildMemoryRow(r) {
  const tr = document.createElement("tr");
  tr.dataset.id = r.id;

  const tdId = document.createElement("td");
  tdId.className = "px-4 py-3 text-sm align-top text-gray-600 font-mono text-xs";
  tdId.textContent = r.id ?? "";
  tr.appendChild(tdId);

  const tdContent = document.createElement("td");
  tdContent.className = "px-4 py-3 text-sm align-top min-w-[200px] break-all";
  const memDiv = document.createElement("div");
  memDiv.className = "max-h-20 overflow-y-auto leading-relaxed text-gray-800";
  memDiv.textContent = r.content || "";
  tdContent.appendChild(memDiv);
  if (r.score != null) {
    const badge = document.createElement("span");
    badge.className = "text-xs px-1.5 py-0.5 rounded-chip bg-purple-100 text-purple-600 font-medium ml-1.5";
    badge.textContent = `${(r.score * 100).toFixed(1)}%`;
    tdContent.appendChild(badge);
  }
  tr.appendChild(tdContent);

  const tdKind = document.createElement("td");
  tdKind.className = "px-4 py-3 text-sm align-top";
  const kindSpan = document.createElement("span");
  kindSpan.className = `text-xs px-2 py-0.5 rounded-chip font-medium ${KIND_COLORS[r.kind] || "bg-gray-100 text-gray-600"}`;
  kindSpan.textContent = KIND_LABELS[r.kind] || r.kind || "";
  tdKind.appendChild(kindSpan);
  tr.appendChild(tdKind);

  const tdUser = document.createElement("td");
  tdUser.className = "px-4 py-3 text-sm align-top text-gray-500";
  tdUser.textContent = r.source_user || "";
  tr.appendChild(tdUser);

  const tdTs = document.createElement("td");
  tdTs.className = "px-4 py-3 text-sm align-top whitespace-nowrap text-gray-500 text-xs";
  tdTs.textContent = formatTs(r.ts);
  tr.appendChild(tdTs);

  const tdActions = document.createElement("td");
  tdActions.className = "px-4 py-3 text-sm align-top";
  const makeBtn = (text, colorCls) => {
    const b = document.createElement("button");
    b.className = `border-none px-2.5 py-1 rounded-chip text-xs cursor-pointer font-medium mr-1 transition ${colorCls}`;
    b.textContent = text;
    return b;
  };
  const editBtn = makeBtn("编辑", "bg-blue-50 text-blue-600 hover:bg-blue-100");
  editBtn.addEventListener("click", () => openEditModal(r.id, r.content || ""));
  const delBtn = makeBtn("删除", "bg-red-50 text-red-600 hover:bg-red-100");
  delBtn.addEventListener("click", () => {
    if (confirm(`确定删除记忆 #${r.id}？此操作不可恢复。`)) deleteMemory(r.id);
  });
  tdActions.appendChild(editBtn);
  tdActions.appendChild(delBtn);
  tr.appendChild(tdActions);

  return tr;
}

function renderMemoryTable(rows) {
  const tbody = $("memory-tbody");
  if (!rows.length) {
    showMemoryHint(_currentQuery ? "搜索无结果" : "暂无记忆");
    return;
  }
  tbody.replaceChildren(...rows.map(buildMemoryRow));
}

async function searchMemory(forcedQuery) {
  const query = (forcedQuery != null ? forcedQuery : $("memory-search-input").value).trim();
  if (!query) { loadMemory(); return; }
  _currentQuery = query;
  showMemoryHint("搜索中…");
  setStatus($("status-memory-mgmt"), "", "");
  try {
    const data = await jsonFetch("/memory/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, top_k: 20, threshold: 0.3 }),
    });
    renderMemoryTable(data || []);
    setStatus($("status-memory-mgmt"), `搜索 "${query}"：${(data || []).length} 条结果`, "ok");
  } catch (e) {
    setStatus($("status-memory-mgmt"), `搜索失败：${e.message}`, "err");
    showMemoryHint("搜索失败");
  }
}

let _editingId = null;

function openEditModal(id, content) {
  _editingId = id;
  const title = $("modal-title");
  if (title) title.textContent = "编辑记忆";
  $("modal-editor").value = content || "";
  $("modal-overlay").classList.remove("hidden");
  setStatus($("status-modal"), "", "");
  setTimeout(() => $("modal-editor").focus(), 0);
}

function openAddModal() {
  _editingId = null;
  const title = $("modal-title");
  if (title) title.textContent = "新增记忆";
  $("modal-editor").value = "";
  $("modal-overlay").classList.remove("hidden");
  setStatus($("status-modal"), "", "");
  setTimeout(() => $("modal-editor").focus(), 0);
}

function closeEditModal() {
  $("modal-overlay").classList.add("hidden");
  _editingId = null;
}

async function saveMemoryEdit() {
  const content = $("modal-editor").value.trim();
  if (!content) {
    setStatus($("status-modal"), "内容不能为空", "err");
    return;
  }
  const btn = $("btn-modal-save");
  const unlock = lockBtn(btn);
  setStatus($("status-modal"), "保存中…", "");
  try {
    if (_editingId == null) {
      await jsonFetch("/memory/store", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content, kind: "manual" }),
      });
      showToast("记忆已新增", "ok");
    } else {
      await jsonFetch(`/memory/${_editingId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ content }),
      });
      showToast("记忆已更新", "ok");
    }
    closeEditModal();
    refreshMemoryView();
  } catch (e) {
    setStatus($("status-modal"), `保存失败：${e.message}`, "err");
    showToast("保存失败", "err");
  } finally {
    unlock();
  }
}

async function deleteMemory(id) {
  setStatus($("status-memory-mgmt"), "删除中…", "");
  try {
    await jsonFetch(`/memory/${id}`, { method: "DELETE" });
    showToast("记忆已删除", "ok");
    refreshMemoryView();
  } catch (e) {
    setStatus($("status-memory-mgmt"), `删除失败：${e.message}`, "err");
    showToast("删除失败", "err");
  }
}

$("btn-reload-memory").addEventListener("click", refreshMemoryView);
$("btn-add-memory").addEventListener("click", openAddModal);
$("btn-search-memory").addEventListener("click", () => searchMemory());
$("memory-search-input").addEventListener("keydown", (e) => { if (e.key === "Enter") searchMemory(); });
$("btn-modal-cancel").addEventListener("click", closeEditModal);
$("btn-modal-save").addEventListener("click", saveMemoryEdit);
$("modal-overlay").addEventListener("click", (e) => {
  if (e.target === $("modal-overlay")) closeEditModal();
});

$("btn-clear-memory").addEventListener("click", async () => {
  if (!confirm("确定清空全部记忆？此操作不可恢复。")) return;
  const btn = $("btn-clear-memory");
  const unlock = lockBtn(btn);
  try {
    const res = await jsonFetch("/memory/clear", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) });
    showToast(`已清空 ${res.deleted || 0} 条记忆`, "ok");
    refreshMemoryView();
  } catch (e) {
    showToast("清空失败", "err");
    setStatus($("status-memory-mgmt"), `清空失败：${e.message}`, "err");
  } finally {
    unlock();
  }
});

// ---- L2 操作 ----

async function l2Action(endpoint, label, confirmText) {
  if (confirmText && !confirm(confirmText)) return;
  setStatus($("status-memory-mgmt"), `${label}中…`, "");
  try {
    const res = await jsonFetch(endpoint, { method: "POST" });
    const parts = [];
    Object.entries(res || {}).forEach(([k, v]) => { if (k !== "errors") parts.push(`${k}=${JSON.stringify(v)}`); });
    const errs = (res && res.errors) || [];
    if (errs.length) parts.push(`错误: ${errs.join(", ")}`);
    showToast(`${label}完成：${parts.join("，")}`, errs.length ? "warn" : "ok");
    setTimeout(refreshMemoryView, 500);
  } catch (e) {
    showToast(`${label}失败：${e.message}`, "err");
    setStatus($("status-memory-mgmt"), `${label}失败：${e.message}`, "err");
  }
}

$("btn-mem-stats").addEventListener("click", async () => {
  try {
    const stats = await jsonFetch("/memory/stats");
    renderMemoryStats(stats, []);
    const lines = Object.entries(stats || {}).map(([k, v]) => `${k}: ${JSON.stringify(v)}`);
    setStatus($("status-memory-mgmt"), lines.join(" | "), "ok");
    showToast("统计已刷新", "ok");
  } catch (e) {
    showToast(`统计加载失败：${e.message}`, "err");
    setStatus($("status-memory-mgmt"), `统计加载失败：${e.message}`, "err");
  }
});
$("btn-mem-compress").addEventListener("click", () => l2Action("/memory/compress", "压缩"));
$("btn-mem-promote").addEventListener("click", () => l2Action("/memory/promote", "晋升"));
$("btn-mem-rebuild").addEventListener("click", () => l2Action("/memory/rebuild-index", "重建索引", "确定从 L2 facts 重建 L3 向量索引？将先清空现有向量库再全量重嵌。"));
$("btn-mem-archive").addEventListener("click", () => l2Action("/memory/archive?before_days=30", "归档"));

document.addEventListener("keydown", (e) => {
  if ($("modal-overlay").classList.contains("hidden")) return;
  if (e.key === "Escape") closeEditModal();
  else if ((e.ctrlKey || e.metaKey) && e.key === "Enter") saveMemoryEdit();
});

// ====================================================================
// 热重载
// ====================================================================

$("btn-reload-config").addEventListener("click", async () => {
  if (!confirm("确定热重载？将停止当前直播/自言自语，重建所有插件。")) return;
  const btn = $("btn-reload-config");
  const unlock = lockBtn(btn);
  try {
    const res = await jsonFetch("/config/reload", { method: "POST" }, 60000);
    const plugins = (res.plugins || []).length;
    showToast(`重载成功：${plugins} 个插件已就绪`, "ok");
    tabLoaded.clear();
    activateTab(currentTab() || "live");
  } catch (e) {
    showToast(`重载失败：${e.message}`, "err");
  } finally {
    unlock();
  }
});

// ====================================================================
// 启动
// ====================================================================

activateTab(currentTab() || "live");
