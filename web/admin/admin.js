/* eslint-disable */
// 管理后台前端逻辑
//   - 直播：启动/停止/状态轮询 + 监控指标
//   - 插件 / LLM / 人设：懒加载，切到对应 tab 才请求
//   - 全部用 textContent 渲染用户内容，避免弹幕里的 HTML 被解释

const $ = (id) => document.getElementById(id);

// ====================================================================
// 通用工具
// ====================================================================

function setStatus(el, msg, kind) {
  el.textContent = msg || "";
  el.className = "status " + (kind || "");
}

function setMetric(el, text, kind) {
  el.textContent = text;
  el.className = "metric-value " + (kind || "");
}

async function jsonFetch(url, init, timeoutMs = 30000) {
  // 给 fetch 套 AbortController：默认 30s 超时。LLM 流式或 ASR 模型首次加载较慢，
  // 30s 是经验值；如果某些调用确定要更长，调用方传 timeoutMs 覆盖。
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
        // FastAPI 校验错误：每项 {loc, msg, type}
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

/** 给按钮加 loading 态，返回还原函数 */
function lockBtn(btn) {
  if (!btn) return () => {};
  const original = btn.textContent;
  btn.classList.add("loading");
  btn.disabled = true;
  return () => {
    btn.classList.remove("loading");
    btn.disabled = false;
    btn.textContent = original;
  };
}

/** Toast 通知：右上角弹出，3s 后自动消失 */
function showToast(msg, type = "ok") {
  const container = $("toast-container");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => {
    el.classList.add("fade-out");
    el.addEventListener("animationend", () => el.remove());
  }, 3000);
}

/** 创建 li 节点，所有文本字段都走 textContent 防 XSS */
function createEntryLi(parts) {
  const li = document.createElement("li");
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
  dot.className = "dot";
  return dot;
}

function makeSpan(cls, text) {
  const s = document.createElement("span");
  s.className = cls;
  s.textContent = text == null ? "" : String(text);
  return s;
}

// 角色 chip：role ∈ {admin, guard, sc, user}；user 返回 null（不显示），
// 其他返回带 src-tag role-XXX 类的 span 节点。
const ROLE_LABELS = { admin: "管理员", guard: "舰长", sc: "SC" };
function makeRoleChip(role) {
  if (!role || role === "user") return null;
  const label = ROLE_LABELS[role];
  if (!label) return null;
  return makeSpan(`src-tag role-${role}`, label);
}

// ====================================================================
// Tab：懒加载 + 切换时通知
// ====================================================================

const tabLoaded = new Set();
const TAB_LOADERS = {
  live: () => loadLive(),
  plugins: () => loadPlugins(),
  llm: () => loadLLM(),
  persona: () => loadPersona(),
  memory: () => loadMemory(),
};

function activateTab(name) {
  document.querySelectorAll(".tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === name);
  });
  document.querySelectorAll(".panel").forEach((p) => {
    p.classList.toggle("active", p.id === `panel-${name}`);
  });
  // 首次激活才拉数据；之后切回来用已有数据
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
  return document.querySelector(".tab.active")?.dataset.tab;
}

// ====================================================================
// 直播：启停 + 轮询
// ====================================================================

let liveProtectUntil = 0; // 启停操作后短暂保护期，避免轮询覆盖反馈文案

async function loadLive(silent) {
  const status = $("status-live");
  if (!silent) setStatus(status, "加载中…", "");
  try {
    const data = await jsonFetch("/live/status");
    renderLive(data);
    if (Date.now() >= liveProtectUntil) {
      setStatus(
        status,
        data.running ? `运行中（${data.source}）` : "已停止",
        data.running ? "ok" : ""
      );
    }
  } catch (e) {
    if (Date.now() >= liveProtectUntil) {
      setStatus(status, `加载失败：${e.message}`, "err");
    }
  }
}

function renderLive(data) {
  // 监控指标
  setMetric(
    $("metric-running"),
    data.running ? "运行中" : "已停止",
    data.running ? "ok" : ""
  );
  setMetric($("metric-source"), data.source || "——");

  const last = data.last_reply;
  const emotions = (last && last.emotions) || [];
  if (emotions.length) {
    const tags = emotions.map((e) => e.tag).filter(Boolean);
    setMetric($("metric-emotion"), tags[tags.length - 1] || "——");
  } else {
    setMetric($("metric-emotion"), "——");
  }

  setMetric(
    $("metric-monologue"),
    data.monologue_running ? "运行中" : "已停止",
    data.monologue_running ? "ok" : ""
  );

  // 队列长度：>50 红、>10 橙、否则正常
  const qs = data.queue_size ?? 0;
  const qKind = qs > 50 ? "err" : qs > 10 ? "warn" : "";
  setMetric($("metric-queue"), String(qs), qKind);

  const caps = [];
  if (data.asr_available) caps.push("ASR");
  if (data.danmaku_available) caps.push("弹幕");
  setMetric(
    $("metric-capability"),
    caps.length ? caps.join(" / ") : "无",
    caps.length ? "" : "warn"
  );

  // 最近输入
  const inputsEl = $("live-inputs");
  inputsEl.replaceChildren();
  const inputs = data.recent_inputs || [];
  if (!inputs.length) {
    const li = document.createElement("li");
    li.className = "hint";
    li.textContent = "尚无";
    inputsEl.appendChild(li);
  } else {
    // 倒序：最新在上
    inputs.slice().reverse().forEach((it) => {
      const isDanmaku = it.source === "danmaku";
      const parts = [
        makeSpan(`src-tag ${isDanmaku ? "danmaku" : "asr"}`, isDanmaku ? "弹幕" : "语音"),
      ];
      // 非 user 角色加一个 chip 标记身份（admin / 舰长 / SC）
      const roleChip = makeRoleChip(it.role);
      if (roleChip) parts.push(roleChip);
      parts.push(makeSpan("user", it.user || ""));
      parts.push(makeSpan("text", it.text || ""));
      const li = createEntryLi(parts);
      inputsEl.appendChild(li);
    });
  }

  // 上一条回复
  const replyEl = $("live-last-reply");
  replyEl.replaceChildren();
  if (!last) {
    const p = document.createElement("p");
    p.className = "hint";
    p.textContent = "尚无";
    replyEl.appendChild(p);
  } else {
    const input = (last.input && last.input.text) || "";
    const reply = last.clean_text || "";

    const inputLine = document.createElement("div");
    inputLine.className = "input-line";
    inputLine.appendChild(makeSpan("label", "输入"));
    inputLine.appendChild(document.createTextNode(input));
    replyEl.appendChild(inputLine);

    const replyLine = document.createElement("div");
    replyLine.className = "reply-line";
    replyLine.appendChild(makeSpan("label", "回复"));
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
  // 启动期至少 2s 内不让轮询覆盖反馈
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

// ---- 管理员文字注入 ----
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
    // 短暂延迟后刷新状态，让回复有时间生成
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

// 轮询：仅当 1) 在直播 tab 2) 页面可见 时拉
setInterval(() => {
  if (document.hidden) return;
  if (currentTab() !== "live") return;
  loadLive(true);
}, 3000);

document.addEventListener("visibilitychange", () => {
  // 页面切回前台时立刻刷新一次，避免显示陈旧数据
  if (!document.hidden && currentTab() === "live") {
    loadLive(true);
  }
});

// ====================================================================
// 插件列表
// ====================================================================

async function loadPlugins() {
  const list = $("plugin-list");
  list.replaceChildren();
  list.innerHTML = '<p class="hint">加载中…</p>';
  try {
    const data = await jsonFetch("/plugins");
    const names = (data && data.plugins) || [];
    list.replaceChildren();
    if (!names.length) {
      list.innerHTML = '<p class="hint">没有已注册的插件</p>';
      return;
    }
    // 按 kind 分组（name 格式 = kind.impl）
    const groups = {};
    names.forEach((n) => {
      const kind = n.includes(".") ? n.split(".")[0] : "other";
      if (!groups[kind]) groups[kind] = [];
      groups[kind].push(n);
    });
    Object.entries(groups).forEach(([kind, plugins]) => {
      const title = document.createElement("div");
      title.className = "plugin-group-title";
      title.textContent = kind.toUpperCase();
      list.appendChild(title);
      const grid = document.createElement("div");
      grid.className = "plugin-grid";
      plugins.forEach((name) => {
        const card = document.createElement("div");
        card.className = "plugin-card";
        card.innerHTML = `<span class="dot"></span><span class="plugin-name">${name}</span><span class="plugin-kind">${kind}</span>`;
        grid.appendChild(card);
      });
      list.appendChild(grid);
    });
  } catch (e) {
    list.replaceChildren();
    list.innerHTML = `<p class="hint">加载失败：${e.message}</p>`;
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
    const form = $("form-llm");
    ["api_base", "api_key", "model"].forEach((k) => {
      if (form[k]) form[k].value = data[k] ?? "";
    });
    setStatus(status, "已加载", "ok");
  } catch (e) {
    setStatus(status, `加载失败：${e.message}`, "err");
  }
}

async function saveLLM() {
  const status = $("status-llm");
  const form = $("form-llm");
  const btn = $("btn-save-llm");
  const payload = {
    api_base: form.api_base.value.trim(),
    api_key: form.api_key.value,
    model: form.model.value.trim(),
  };
  const unlock = lockBtn(btn);
  setStatus(status, "保存中…", "");
  try {
    await jsonFetch("/config/llm", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    setStatus(status, "已保存（重启服务后生效）", "ok");
    showToast("LLM 配置已保存", "ok");
  } catch (e) {
    setStatus(status, `保存失败：${e.message}`, "err");
    showToast("保存失败", "err");
  } finally {
    unlock();
  }
}

$("btn-reload-llm").addEventListener("click", loadLLM);
$("btn-save-llm").addEventListener("click", saveLLM);

// API Key 显示/隐藏切换（通用：所有 .toggle-vis 按钮）
document.addEventListener("click", (e) => {
  const btn = e.target.closest(".toggle-vis");
  if (!btn) return;
  const targetId = btn.dataset.target;
  let input;
  if (targetId) {
    // data-target 是 input name，优先在按钮所在 form 里找
    const form = btn.closest("form");
    if (form) {
      input = form.elements[targetId];
    }
    if (!input) {
      input = document.querySelector(`input[name="${targetId}"]`);
    }
  } else {
    // 兼容旧 LLM 面板的 btn-toggle-apikey
    input = $("form-llm")?.elements?.api_key;
  }
  if (!input) return;
  const isHidden = input.type === "password";
  input.type = isHidden ? "text" : "password";
  btn.textContent = isHidden ? "🙈" : "👁";
});

// ====================================================================
// 人设配置
// ====================================================================

async function loadPersona() {
  const status = $("status-persona");
  const editor = $("persona-editor");
  setStatus(status, "加载中…", "");
  try {
    const data = await jsonFetch("/config/persona");
    editor.value = JSON.stringify(data, null, 2);
    setStatus(status, "已加载", "ok");
  } catch (e) {
    setStatus(status, `加载失败：${e.message}`, "err");
  }
}

function formatPersona() {
  const status = $("status-persona");
  const editor = $("persona-editor");
  try {
    const obj = JSON.parse(editor.value);
    editor.value = JSON.stringify(obj, null, 2);
    setStatus(status, "已格式化", "ok");
  } catch (e) {
    setStatus(status, `JSON 格式错误：${e.message}`, "err");
  }
}

async function savePersona() {
  const status = $("status-persona");
  const editor = $("persona-editor");
  const btn = $("btn-save-persona");
  let payload;
  try {
    payload = JSON.parse(editor.value);
  } catch (e) {
    setStatus(status, `JSON 语法错误：${e.message}`, "err");
    showToast("JSON 格式有误，请检查", "err");
    return;
  }
  const unlock = lockBtn(btn);
  setStatus(status, "保存中…", "");
  try {
    await jsonFetch("/config/persona", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    setStatus(status, "已保存（重启服务后生效）", "ok");
    showToast("人设配置已保存", "ok");
  } catch (e) {
    setStatus(status, `保存失败：${e.message}`, "err");
    showToast("保存失败", "err");
  } finally {
    unlock();
  }
}

$("btn-reload-persona").addEventListener("click", loadPersona);
$("btn-format-persona").addEventListener("click", formatPersona);
$("btn-save-persona").addEventListener("click", savePersona);

// ====================================================================
// 直播配置面板（弹幕 / 音频 / ASR）
// ====================================================================

function fillForm(form, data) {
  Object.entries(data || {}).forEach(([k, v]) => {
    const el = form.elements[k];
    if (!el) return;
    el.value = v == null ? "" : String(v);
  });
}

function readForm(form, fields) {
  const out = {};
  fields.forEach(({ name, type }) => {
    const el = form.elements[name];
    if (!el) return;
    const raw = el.value;
    if (type === "number") {
      if (raw === "") return; // 缺省由后端默认
      const n = Number(raw);
      if (!Number.isNaN(n)) out[name] = n;
    } else if (type === "nullable-string") {
      out[name] = raw === "" ? null : raw;
    } else {
      if (raw === "") return;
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
      // admin_uids 后端是 number[]，前端展示成逗号分隔字符串
      const uids = Array.isArray(data.admin_uids) ? data.admin_uids.join(", ") : "";
      fillForm($("form-danmaku"), { ...data, admin_uids: uids });
    } else if (name === "live") {
      const data = await jsonFetch("/config/live");
      // 加载音频设备列表填充 select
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
        } catch (_) { /* 设备加载失败不影响主流程 */ }
      }
      // 设置当前值
      if (sel && data.audio_output_device != null) {
        sel.value = String(data.audio_output_device);
      }
    } else if (name === "monologue") {
      const data = await jsonFetch("/config/monologue");
      const form = $("form-monologue");
      fillForm(form, {
        enabled: data.enabled ? "true" : "false",
        idle_seconds: data.idle_seconds,
        jitter_seconds: data.jitter_seconds,
        history_size: data.history_size,
      });
    } else if (name === "memory") {
      const data = await jsonFetch("/config/memory");
      const form = $("form-memory");
      fillForm(form, {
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
      const form = $("form-motion");
      fillForm(form, {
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
      // admin_uids：逗号/空格分隔的字符串 → int[]，过滤掉非数字
      const rawUids = form.elements.admin_uids ? form.elements.admin_uids.value : "";
      payload.admin_uids = rawUids
        .split(/[,，\s]+/)
        .map((s) => s.trim())
        .filter(Boolean)
        .map((s) => Number(s))
        .filter((n) => Number.isFinite(n) && n > 0);
      url = "/config/danmaku";
    } else if (name === "live") {
      const form = $("form-live-cfg");
      payload = readForm(form, [
        { name: "audio_output_device", type: "nullable-string" },
      ]);
      url = "/config/live";
    } else if (name === "monologue") {
      const form = $("form-monologue");
      const enabledRaw = form.elements.enabled.value;
      payload = readForm(form, [
        { name: "idle_seconds", type: "number" },
        { name: "jitter_seconds", type: "number" },
        { name: "history_size", type: "number" },
      ]);
      payload.enabled = enabledRaw === "true";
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
      const form = $("form-motion");
      payload = readForm(form, [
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
          { name: "model_size", type: "string" },
          { name: "device", type: "string" },
          { name: "compute_type", type: "string" },
          { name: "language", type: "string" },
          { name: "input_device", type: "nullable-string" },
          { name: "vad_aggressiveness", type: "number" },
          { name: "silence_ms", type: "number" },
          { name: "min_speech_ms", type: "number" },
          { name: "model_repo", type: "string" },
          { name: "model_path", type: "nullable-string" },
          { name: "cache_dir", type: "nullable-string" },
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
  const impl = $("form-asr").elements.impl.value;
  $("asr-whisper-params").hidden = impl !== "whisper";
}

// 配置卡片按钮通用绑定：data-cfg=danmaku|live|asr, data-act=reload|save
document.querySelectorAll("[data-cfg]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const name = btn.dataset.cfg;
    const act = btn.dataset.act;
    if (act === "reload") reloadConfig(name);
    else if (act === "save") saveConfig(name, btn);
  });
});

$("form-asr").elements.impl.addEventListener("change", toggleWhisperParams);

// 直播 tab 加载：状态 + 四个配置卡片一起拉。
// 顶部"刷新"按钮和 tab 首次激活都走这里，避免出现"刷新只拉部分数据"的不一致行为。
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
// 已知合法 kind 白名单：决定是否把 kind 当成 CSS class 落到 DOM 上
const KNOWN_KINDS = new Set(["turn", "manual", "auto_pick"]);

// 当前列表的查询上下文：null=最近列表，字符串=搜索关键字
// 编辑/删除/新增后据此决定刷新走 list_recent 还是 search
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
  td.className = "hint";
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
    // 并行拉 L3 记忆列表 + L2 统计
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
    item.className = "stat-item";
    item.innerHTML = `${label} <strong>${value}</strong>`;
    el.appendChild(item);
  };

  // L2 统计（来自 /memory/stats）
  if (stats && stats.enabled !== undefined) {
    addStat("L2·turns", stats.l2_turns ?? 0);
    addStat("L2·facts", stats.l2_facts ?? 0);
    addStat("L2·events", stats.l2_events ?? 0);
    addStat("L2·archived", stats.l2_archived ?? 0);
    addStat("L2·待压缩", stats.l2_uncompressed ?? 0);
    addStat("L3·cache", stats.l3_cache_hits ?? 0);
    return;
  }

  // 回退：旧版从 L3 列表统计
  const total = rows.length;
  const counts = {};
  rows.forEach((r) => { counts[r.kind] = (counts[r.kind] || 0) + 1; });
  addStat("L3 总计", total);
  Object.entries(KIND_LABELS).forEach(([k, label]) => {
    if (counts[k]) addStat(label, counts[k]);
  });
}

// 刷新当前视图：搜索上下文下走搜索接口，否则走最近列表
async function refreshMemoryView() {
  if (_currentQuery) return searchMemory(_currentQuery);
  return loadMemory();
}

function buildMemoryRow(r) {
  const tr = document.createElement("tr");
  tr.dataset.id = r.id;

  const tdId = document.createElement("td");
  tdId.className = "col-id";
  tdId.textContent = r.id ?? "";
  tr.appendChild(tdId);

  const tdContent = document.createElement("td");
  tdContent.className = "col-content";
  const memDiv = document.createElement("div");
  memDiv.className = "mem-content";
  memDiv.textContent = r.content || "";
  tdContent.appendChild(memDiv);
  // 搜索模式下显示相似度分数
  if (r.score != null) {
    const badge = document.createElement("span");
    badge.className = "score-badge";
    badge.textContent = `${(r.score * 100).toFixed(1)}%`;
    tdContent.appendChild(badge);
  }
  tr.appendChild(tdContent);

  const tdKind = document.createElement("td");
  tdKind.className = "col-kind";
  const kindSpan = document.createElement("span");
  kindSpan.classList.add("kind-tag");
  if (KNOWN_KINDS.has(r.kind)) kindSpan.classList.add(r.kind);
  kindSpan.textContent = KIND_LABELS[r.kind] || r.kind || "";
  tdKind.appendChild(kindSpan);
  tr.appendChild(tdKind);

  const tdUser = document.createElement("td");
  tdUser.className = "col-user";
  tdUser.textContent = r.source_user || "";
  tr.appendChild(tdUser);

  const tdTs = document.createElement("td");
  tdTs.className = "col-ts";
  tdTs.textContent = formatTs(r.ts);
  tr.appendChild(tdTs);

  const tdActions = document.createElement("td");
  tdActions.className = "col-actions";
  const editBtn = document.createElement("button");
  editBtn.className = "btn-sm edit-btn";
  editBtn.textContent = "编辑";
  editBtn.addEventListener("click", () => openEditModal(r.id, r.content || ""));
  const delBtn = document.createElement("button");
  delBtn.className = "btn-sm del-btn";
  delBtn.textContent = "删除";
  delBtn.addEventListener("click", () => {
    if (confirm(`确定删除记忆 #${r.id}？此操作不可恢复。`)) {
      deleteMemory(r.id);
    }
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

// ---- 编辑/新增弹窗 ----
// _editingId === null 表示新增；否则为目标记忆的 id

let _editingId = null;

function openEditModal(id, content) {
  _editingId = id;
  const title = $("modal-title");
  if (title) title.textContent = "编辑记忆";
  $("modal-editor").value = content || "";
  $("modal-overlay").hidden = false;
  setStatus($("status-modal"), "", "");
  setTimeout(() => $("modal-editor").focus(), 0);
}

function openAddModal() {
  _editingId = null;
  const title = $("modal-title");
  if (title) title.textContent = "新增记忆";
  $("modal-editor").value = "";
  $("modal-overlay").hidden = false;
  setStatus($("status-modal"), "", "");
  setTimeout(() => $("modal-editor").focus(), 0);
}

function closeEditModal() {
  $("modal-overlay").hidden = true;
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
$("memory-search-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") searchMemory();
});
$("btn-modal-cancel").addEventListener("click", closeEditModal);
$("btn-modal-save").addEventListener("click", saveMemoryEdit);
// 点击遮罩关闭
$("modal-overlay").addEventListener("click", (e) => {
  if (e.target === $("modal-overlay")) closeEditModal();
});

// 清空全部记忆
$("btn-clear-memory").addEventListener("click", async () => {
  if (!confirm("确定清空全部记忆？此操作不可恢复。")) return;
  const btn = $("btn-clear-memory");
  const unlock = lockBtn(btn);
  try {
    const res = await jsonFetch("/memory/clear", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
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
    // 延迟刷新统计和列表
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
// Escape 关闭，Ctrl/Cmd+Enter 提交
document.addEventListener("keydown", (e) => {
  if ($("modal-overlay").hidden) return;
  if (e.key === "Escape") closeEditModal();
  else if ((e.ctrlKey || e.metaKey) && e.key === "Enter") saveMemoryEdit();
});

// ====================================================================
// 热重载配置
// ====================================================================

$("btn-reload-config").addEventListener("click", async () => {
  if (!confirm("确定热重载？将停止当前直播/自言自语，重建所有插件。")) return;
  const btn = $("btn-reload-config");
  const unlock = lockBtn(btn);
  try {
    const res = await jsonFetch("/config/reload", { method: "POST" }, 60000);
    const plugins = (res.plugins || []).length;
    showToast(`重载成功：${plugins} 个插件已就绪`, "ok");
    // 刷新当前 tab 数据
    tabLoaded.clear();
    activateTab(currentTab() || "live");
  } catch (e) {
    showToast(`重载失败：${e.message}`, "err");
  } finally {
    unlock();
  }
});

// ====================================================================
// 启动：仅加载默认 tab（live）
// ====================================================================

activateTab(currentTab() || "live");

