/* 铃可管理后台 — 扁平化 Material Design 风格
   功能：直播控制 / 插件列表 / LLM+人设配置 / 记忆管理
   所有 API 调用与原版保持一致。
*/

const $ = (id) => document.getElementById(id);

// ====================================================================
// 通用工具
// ====================================================================

function setStatus(el, msg, kind) {
  el.textContent = msg || '';
  const color = kind === 'ok' ? 'text-emerald-600' : kind === 'err' ? 'text-red-500' : kind === 'warn' ? 'text-amber-500' : '';
  el.className = 'text-sm min-h-[20px] ' + color;
}

function setMetric(el, text, kind) {
  el.textContent = text;
  const color = kind === 'ok' ? 'text-emerald-600' : kind === 'err' ? 'text-red-500' : kind === 'warn' ? 'text-amber-500' : 'text-zinc-900';
  el.className = 'text-base font-semibold tracking-tight ' + color;
}

async function jsonFetch(url, init, timeoutMs = 30000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  let resp;
  try {
    resp = await fetch(url, { ...(init || {}), signal: ctrl.signal });
  } catch (e) {
    if (e && e.name === 'AbortError') throw new Error(`请求超时（${timeoutMs / 1000}s）：${url}`);
    throw e;
  } finally {
    clearTimeout(timer);
  }
  const text = await resp.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (_) { /* empty */ }
  if (!resp.ok) {
    let detail = text || resp.statusText;
    if (data && data.detail !== undefined) {
      const d = data.detail;
      if (Array.isArray(d)) detail = d.map((it) => {
        const loc = Array.isArray(it.loc) ? it.loc.join('.') : '';
        return `${loc}: ${it.msg || it.type || JSON.stringify(it)}`;
      }).join('; ');
      else if (typeof d === 'string') detail = d;
      else detail = JSON.stringify(d);
    }
    throw new Error(`${resp.status} ${detail}`);
  }
  return data;
}

function lockBtn(btn) {
  if (!btn) return () => {};
  const originalHTML = btn.innerHTML;
  btn.classList.add('opacity-40', 'pointer-events-none');
  btn.disabled = true;
  return () => {
    btn.classList.remove('opacity-40', 'pointer-events-none');
    btn.disabled = false;
    btn.innerHTML = originalHTML;
  };
}

function showToast(msg, type) {
  type = type || 'ok';
  const container = $('toast-container');
  if (!container) return;
  const el = document.createElement('div');
  const bg = type === 'ok' ? 'bg-zinc-800' : type === 'err' ? 'bg-red-500' : 'bg-amber-500';
  el.className = `toast-enter px-4 py-2.5 rounded-lg text-sm font-medium text-white shadow-lg flex items-center gap-2 ${bg}`;
  const icon = document.createElement('span');
  icon.className = 'material-symbols-outlined text-lg';
  icon.textContent = type === 'ok' ? 'check_circle' : type === 'err' ? 'error' : 'warning';
  el.appendChild(icon);
  el.appendChild(document.createTextNode(msg));
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = '0';
    el.style.transform = 'translateY(-8px)';
    el.style.transition = 'all .2s ease-in';
    el.addEventListener('transitionend', () => el.remove());
  }, 3000);
}

// DOM 构建辅助
function makeSpan(cls, text) {
  const s = document.createElement('span');
  s.className = cls;
  s.textContent = text == null ? '' : String(text);
  return s;
}

function makeChip(text, cls) {
  return makeSpan(`text-xs px-2 py-0.5 rounded-md font-medium shrink-0 ${cls}`, text);
}

const ROLE_LABELS = { admin: '管理员', guard: '舰长', sc: 'SC' };
const ROLE_COLORS = { admin: 'bg-amber-100 text-amber-700', guard: 'bg-red-100 text-red-700', sc: 'bg-purple-100 text-purple-700' };

function makeRoleChip(role) {
  if (!role || role === 'user') return null;
  const label = ROLE_LABELS[role];
  if (!label) return null;
  return makeChip(label, ROLE_COLORS[role] || '');
}

function createEntryLi(parts) {
  const li = document.createElement('li');
  li.className = 'px-4 py-2.5 flex items-center gap-3 text-sm';
  parts.forEach((p) => {
    if (typeof p === 'string') {
      const span = document.createElement('span');
      span.textContent = p;
      li.appendChild(span);
    } else if (p instanceof Node) {
      li.appendChild(p);
    }
  });
  return li;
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
  document.querySelectorAll('.tab').forEach((b) => {
    const isActive = b.dataset.tab === name;
    b.classList.toggle('border-brand-600', isActive);
    b.classList.toggle('text-brand-600', isActive);
    b.classList.toggle('border-transparent', !isActive);
    b.classList.toggle('text-zinc-500', !isActive);
  });
  document.querySelectorAll('.panel').forEach((p) => {
    const show = p.id === `panel-${name}`;
    p.classList.toggle('hidden', !show);
  });
  if (!tabLoaded.has(name)) {
    tabLoaded.add(name);
    const loader = TAB_LOADERS[name];
    if (loader) loader();
  }
}

document.querySelectorAll('.tab').forEach((btn) => {
  btn.addEventListener('click', () => activateTab(btn.dataset.tab));
});

function currentTab() {
  const active = document.querySelector('.tab.border-brand-600');
  return active ? active.dataset.tab : null;
}

// ====================================================================
// Toast CSS animation (inlined — no external CSS file)
// ====================================================================
const styleEl = document.createElement('style');
styleEl.textContent = `
  @keyframes toast-in { from { opacity:0; transform:translateY(12px) scale(.96); } to { opacity:1; transform:translateY(0) scale(1); } }
  .toast-enter { animation: toast-in .2s cubic-bezier(0,0,.2,1); }
  ::-webkit-scrollbar { width: 5px; height: 5px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: #d4d4d8; border-radius: 999px; }
  ::-webkit-scrollbar-thumb:hover { background: #a1a1aa; }
  .scrollbar-hide { -ms-overflow-style: none; scrollbar-width: none; }
  .scrollbar-hide::-webkit-scrollbar { display: none; }
`;
document.head.appendChild(styleEl);

// ====================================================================
// 直播
// ====================================================================

let liveProtectUntil = 0;

async function loadLive(silent) {
  const status = $('status-live');
  if (!silent) setStatus(status, '加载中…', '');
  try {
    const data = await jsonFetch('/live/status');
    renderLive(data);
    if (Date.now() >= liveProtectUntil) {
      setStatus(status, data.running ? `运行中（${data.source}）` : '已停止', data.running ? 'ok' : '');
    }
  } catch (e) {
    if (Date.now() >= liveProtectUntil) {
      setStatus(status, `加载失败：${e.message}`, 'err');
    }
  }
}

function renderLive(data) {
  setMetric($('metric-running'), data.running ? '运行中' : '已停止', data.running ? 'ok' : '');
  setMetric($('metric-source'), data.source || '——');

  const last = data.last_reply;
  const emotions = (last && last.emotions) || [];
  if (emotions.length) {
    const tags = emotions.map((e) => e.tag).filter(Boolean);
    setMetric($('metric-emotion'), tags[tags.length - 1] || '——');
  } else {
    setMetric($('metric-emotion'), '——');
  }

  setMetric($('metric-monologue'), data.monologue_running ? '运行中' : '已停止', data.monologue_running ? 'ok' : '');

  const qs = data.queue_size ?? 0;
  const qKind = qs > 50 ? 'err' : qs > 10 ? 'warn' : '';
  setMetric($('metric-queue'), String(qs), qKind);

  const caps = [];
  if (data.asr_available) caps.push('ASR');
  if (data.danmaku_available) caps.push('弹幕');
  setMetric($('metric-capability'), caps.length ? caps.join(' / ') : '无', caps.length ? '' : 'warn');

  // 最近输入
  const inputsEl = $('live-inputs');
  inputsEl.replaceChildren();
  const inputs = data.recent_inputs || [];
  if (!inputs.length) {
    const li = document.createElement('li');
    li.className = 'text-zinc-400 italic text-sm text-center py-8';
    li.textContent = '尚无';
    inputsEl.appendChild(li);
  } else {
    inputs.slice().reverse().forEach((it) => {
      const isDanmaku = it.source === 'danmaku';
      const sCls = isDanmaku ? 'bg-brand-100 text-brand-600' : 'bg-blue-100 text-blue-600';
      const parts = [makeChip(isDanmaku ? '弹幕' : '语音', sCls)];
      const rc = makeRoleChip(it.role);
      if (rc) parts.push(rc);
      parts.push(makeSpan('text-zinc-400 text-sm shrink-0', it.user || ''));
      parts.push(makeSpan('text-zinc-800 text-sm break-all', it.text || ''));
      inputsEl.appendChild(createEntryLi(parts));
    });
  }

  // 上一条回复
  const replyEl = $('live-last-reply');
  replyEl.replaceChildren();
  if (!last) {
    const p = document.createElement('p');
    p.className = 'text-zinc-400 italic m-0';
    p.textContent = '尚无';
    replyEl.appendChild(p);
  } else {
    const input = (last.input && last.input.text) || '';
    const reply = last.clean_text || '';

    const inputLine = document.createElement('div');
    inputLine.className = 'text-zinc-400 mb-2 break-all text-sm';
    inputLine.appendChild(makeSpan('text-xs text-zinc-400 mr-2 font-medium', '输入'));
    inputLine.appendChild(document.createTextNode(input));
    replyEl.appendChild(inputLine);

    const replyLine = document.createElement('div');
    replyLine.className = 'text-zinc-800 break-all text-sm';
    replyLine.appendChild(makeSpan('text-xs text-zinc-400 mr-2 font-medium', '回复'));
    replyLine.appendChild(document.createTextNode(reply));
    replyEl.appendChild(replyLine);
  }
}

async function startLive() {
  const status = $('status-live');
  const btn = $('btn-start-live');
  const source = $('live-source').value || null;
  const unlock = lockBtn(btn);
  setStatus(status, '启动中…', '');
  liveProtectUntil = Date.now() + 2000;
  try {
    const data = await jsonFetch('/live/start', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ source }),
    });
    renderLive(data);
    setStatus(status, `运行中（${data.source}）`, 'ok');
  } catch (e) {
    setStatus(status, `启动失败：${e.message}`, 'err');
  } finally {
    unlock();
    liveProtectUntil = Date.now() + 1500;
  }
}

async function stopLive() {
  const status = $('status-live');
  const btn = $('btn-stop-live');
  const unlock = lockBtn(btn);
  setStatus(status, '停止中…', '');
  liveProtectUntil = Date.now() + 2000;
  try {
    const data = await jsonFetch('/live/stop', { method: 'POST' });
    renderLive(data);
    setStatus(status, '已停止', '');
  } catch (e) {
    setStatus(status, `停止失败：${e.message}`, 'err');
  } finally {
    unlock();
    liveProtectUntil = Date.now() + 1500;
  }
}

$('btn-reload-live').addEventListener('click', () => reloadLiveTab());
$('btn-start-live').addEventListener('click', startLive);
$('btn-stop-live').addEventListener('click', stopLive);

// 自言自语
async function monoAction(action) {
  const btn = $(action === 'start' ? 'btn-mono-start' : 'btn-mono-stop');
  const unlock = lockBtn(btn);
  try {
    const data = await jsonFetch(`/monologue/${action}`, { method: 'POST' });
    setMetric($('metric-monologue'), data.monologue_running ? '运行中' : '已停止', data.monologue_running ? 'ok' : '');
  } catch (e) {
    setStatus($('status-live'), `自言自语${action === 'start' ? '启动' : '停止'}失败：${e.message}`, 'err');
  } finally {
    unlock();
  }
}

$('btn-mono-start').addEventListener('click', () => monoAction('start'));
$('btn-mono-stop').addEventListener('click', () => monoAction('stop'));

// 管理员注入
async function injectText() {
  const input = $('inject-input');
  const text = input.value.trim();
  if (!text) return;
  const btn = $('btn-inject');
  const unlock = lockBtn(btn);
  try {
    await jsonFetch('/live/inject', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    input.value = '';
    showToast('已发送', 'ok');
    setTimeout(() => loadLive(true), 2000);
  } catch (e) {
    showToast(`发送失败：${e.message}`, 'err');
  } finally {
    unlock();
  }
}

$('btn-inject').addEventListener('click', injectText);
$('inject-input').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') injectText();
});

// 直播状态轮询
setInterval(() => {
  if (document.hidden) return;
  if (currentTab() !== 'live') return;
  loadLive(true);
}, 3000);

document.addEventListener('visibilitychange', () => {
  if (!document.hidden && currentTab() === 'live') loadLive(true);
});

// ====================================================================
// 配置表单（通用 reload / save）
// ====================================================================

const CFG_ENDPOINTS = {
  danmaku: '/config/danmaku',
  live: '/config/live',
  monologue: '/config/monologue',
  memory: '/config/memory',
  asr: '/config/asr',
};

async function reloadConfig(name) {
  const statusEl = $(`status-${name}`);
  const endpoint = CFG_ENDPOINTS[name];
  if (!endpoint) return;
  setStatus(statusEl, '加载中…', '');
  try {
    const data = await jsonFetch(endpoint);
    populateForm($(`form-${name}`), data);
    if (name === 'asr') toggleWhisperParams();
    if (name === 'live') loadAudioDevices();
    setStatus(statusEl, '', '');
  } catch (e) {
    setStatus(statusEl, `加载失败：${e.message}`, 'err');
  }
}

function populateForm(form, data) {
  if (!form || !data) return;
  const els = form.elements;
  for (const key of Object.keys(data)) {
    const el = els[key];
    if (!el) continue;
    const val = data[key];
    if (el.type === 'checkbox') {
      el.checked = !!val;
    } else if (Array.isArray(val)) {
      el.value = val.join(', ');
    } else {
      el.value = val ?? '';
    }
  }
  // 递归填充嵌套 section（如 ASR params）
  for (const key of Object.keys(data)) {
    const val = data[key];
    if (val && typeof val === 'object' && !Array.isArray(val)) {
      populateForm(form, val);
    }
  }
}

function collectForm(form) {
  const payload = {};
  const els = form.elements;
  // 顶层字段
  for (const el of els) {
    if (!el.name) continue;
    if (el.type === 'checkbox') {
      payload[el.name] = el.checked;
    } else if (el.type === 'number') {
      const v = parseFloat(el.value);
      payload[el.name] = Number.isNaN(v) ? (el.value || '') : v;
    } else {
      payload[el.name] = el.value;
    }
  }
  return payload;
}

function packNested(flatPayload, parentKey) {
  // 把 flat form 中有 name 的字段打包：非 parent 层的字段直接作为顶层
  // ASR 特殊处理：impl + params（whisper 字段嵌入 params）
  if (parentKey === 'asr') {
    const impl = flatPayload.impl || 'mock';
    const params = {};
    const topFields = new Set(['impl']);
    for (const [k, v] of Object.entries(flatPayload)) {
      if (!topFields.has(k)) params[k] = v;
    }
    return { impl, params };
  }
  return flatPayload;
}

async function saveConfig(name, btn) {
  const endpoint = CFG_ENDPOINTS[name];
  const statusEl = $(`status-${name}`);
  if (!endpoint) return;
  const form = $(`form-${name}`);
  if (!form) return;
  const unlock = lockBtn(btn);
  setStatus(statusEl, '保存中…', '');
  try {
    const flatData = collectForm(form);
    const payload = packNested(flatData, name);
    await jsonFetch(endpoint, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    setStatus(statusEl, '已保存（重启服务后生效）', 'ok');
  } catch (e) {
    setStatus(statusEl, `保存失败：${e.message}`, 'err');
  } finally {
    unlock();
  }
}

function toggleWhisperParams() {
  $('asr-whisper-params').hidden = $('form-asr').elements.impl.value !== 'whisper';
}

document.querySelectorAll('[data-cfg]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const name = btn.dataset.cfg;
    const act = btn.dataset.act;
    if (act === 'reload') reloadConfig(name);
    else if (act === 'save') saveConfig(name, btn);
  });
});

$('form-asr').elements.impl.addEventListener('change', toggleWhisperParams);

// 音频设备列表
async function loadAudioDevices() {
  try {
    const data = await jsonFetch('/devices/audio');
    const sel = $('sel-audio-output');
    if (!sel) return;
    sel.innerHTML = '<option value="">系统默认扬声器</option>';
    (data.outputs || []).forEach((dev) => {
      const opt = document.createElement('option');
      opt.value = dev.index;
      opt.textContent = `${dev.name}${dev.is_default ? ' [默认]' : ''}`;
      sel.appendChild(opt);
    });
  } catch (_) { /* 静默失败 */ }
}

async function reloadLiveTab() {
  await loadLive(false);
  reloadConfig('danmaku');
  reloadConfig('live');
  reloadConfig('monologue');
  reloadConfig('memory');
  reloadConfig('asr');
}
TAB_LOADERS.live = reloadLiveTab;

// ====================================================================
// 插件列表
// ====================================================================

async function loadPlugins() {
  const list = $('plugin-list');
  list.innerHTML = '<p class="text-sm text-zinc-400 italic text-center py-10">加载中…</p>';
  try {
    const data = await jsonFetch('/plugins');
    const names = (data && data.plugins) || [];
    list.replaceChildren();
    if (!names.length) {
      list.innerHTML = '<p class="text-sm text-zinc-400 italic text-center py-10">没有已注册的插件</p>';
      return;
    }
    const groups = {};
    names.forEach((n) => {
      const kind = n.includes('.') ? n.split('.')[0] : 'other';
      if (!groups[kind]) groups[kind] = [];
      groups[kind].push(n);
    });
    Object.entries(groups).forEach(([kind, plugins]) => {
      const title = document.createElement('div');
      title.className = 'text-xs font-semibold text-zinc-400 uppercase tracking-wide mt-5 mb-2 first:mt-0';
      title.textContent = kind.toUpperCase();
      list.appendChild(title);
      const grid = document.createElement('div');
      grid.className = 'grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2';
      plugins.forEach((name) => {
        const card = document.createElement('div');
        card.className = 'bg-white border border-zinc-200 rounded-xl px-4 py-3 flex items-center gap-2.5';
        const dot = document.createElement('span');
        dot.className = 'w-2 h-2 rounded-full bg-emerald-400 shrink-0';
        card.appendChild(dot);
        const span = document.createElement('span');
        span.className = 'text-sm font-medium text-zinc-700';
        span.textContent = name;
        card.appendChild(span);
        grid.appendChild(card);
      });
      list.appendChild(grid);
    });
  } catch (e) {
    list.innerHTML = `<p class="text-sm text-red-500 text-center py-10">加载失败：${e.message}</p>`;
  }
}

$('btn-reload-plugins').addEventListener('click', loadPlugins);

// ====================================================================
// LLM 配置
// ====================================================================

async function loadLLM() {
  const status = $('status-llm');
  setStatus(status, '加载中…', '');
  try {
    const data = await jsonFetch('/config/llm');
    populateForm($('form-llm'), data);
    setStatus(status, '', '');
  } catch (e) {
    setStatus(status, `加载失败：${e.message}`, 'err');
  }
}

$('btn-reload-llm').addEventListener('click', loadLLM);

$('btn-save-llm').addEventListener('click', async function () {
  const status = $('status-llm');
  const form = $('form-llm');
  const unlock = lockBtn(this);
  setStatus(status, '保存中…', '');
  try {
    const payload = collectForm(form);
    await jsonFetch('/config/llm', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    setStatus(status, '已保存（重启服务后生效）', 'ok');
  } catch (e) {
    setStatus(status, `保存失败：${e.message}`, 'err');
  } finally {
    unlock();
  }
});

// API Key 可见性切换
$('btn-toggle-apikey').addEventListener('click', () => {
  const input = $('form-llm').elements.api_key;
  const icon = $('btn-toggle-apikey').querySelector('.material-symbols-outlined');
  if (input.type === 'password') {
    input.type = 'text';
    icon.textContent = 'visibility_off';
  } else {
    input.type = 'password';
    icon.textContent = 'visibility';
  }
});

// ====================================================================
// 人设配置
// ====================================================================

async function loadPersona() {
  const status = $('status-persona');
  setStatus(status, '加载中…', '');
  try {
    const data = await jsonFetch('/config/persona');
    $('persona-editor').value = JSON.stringify(data, null, 2);
    setStatus(status, '', '');
  } catch (e) {
    setStatus(status, `加载失败：${e.message}`, 'err');
  }
}

$('btn-reload-persona').addEventListener('click', loadPersona);

$('btn-format-persona').addEventListener('click', () => {
  const editor = $('persona-editor');
  try {
    const obj = JSON.parse(editor.value);
    editor.value = JSON.stringify(obj, null, 2);
    showToast('已格式化', 'ok');
  } catch (e) {
    showToast(`JSON 解析失败：${e.message}`, 'err');
  }
});

$('btn-save-persona').addEventListener('click', async function () {
  const status = $('status-persona');
  const editor = $('persona-editor');
  const unlock = lockBtn(this);
  setStatus(status, '保存中…', '');
  try {
    const payload = JSON.parse(editor.value);
    await jsonFetch('/config/persona', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    setStatus(status, '已保存（重启服务后生效）', 'ok');
  } catch (e) {
    setStatus(status, `保存失败：${e.message}`, 'err');
  } finally {
    unlock();
  }
});

// ====================================================================
// 记忆管理
// ====================================================================

const KIND_LABELS = { turn: '对话', manual: '手动', auto_pick: '自动' };
const KIND_COLORS = {
  turn: 'bg-emerald-100 text-emerald-700',
  manual: 'bg-orange-100 text-orange-700',
  auto_pick: 'bg-blue-100 text-blue-700',
};
let _currentQuery = null;

function formatTs(ts) {
  if (!ts) return '';
  const d = new Date(Number(ts) * 1000);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function makeMemoryHintRow(text) {
  const tr = document.createElement('tr');
  const td = document.createElement('td');
  td.colSpan = 6;
  td.className = 'text-center text-zinc-400 italic py-10';
  td.textContent = text;
  tr.appendChild(td);
  return tr;
}

function showMemoryHint(text) {
  $('memory-tbody').replaceChildren(makeMemoryHintRow(text));
}

async function loadMemory() {
  _currentQuery = null;
  const input = $('memory-search-input');
  if (input) input.value = '';
  showMemoryHint('加载中…');
  setStatus($('status-memory-mgmt'), '', '');
  try {
    const [data, stats] = await Promise.all([
      jsonFetch('/memory/recent?limit=200'),
      jsonFetch('/memory/stats').catch(() => null),
    ]);
    renderMemoryStats(stats, data || []);
    renderMemoryTable(data || []);
    setStatus($('status-memory-mgmt'), `共 ${(data || []).length} 条`, 'ok');
  } catch (e) {
    setStatus($('status-memory-mgmt'), `加载失败：${e.message}`, 'err');
    showMemoryHint('加载失败');
  }
}

function renderMemoryStats(stats, rows) {
  const el = $('memory-stats');
  if (!el) return;
  el.innerHTML = '';
  const addStat = (label, value) => {
    const item = document.createElement('span');
    item.className = 'text-xs text-zinc-600 bg-white border border-zinc-200 rounded-lg px-3 py-1.5 font-medium';
    item.innerHTML = `${label} <strong class="text-brand-600 font-semibold ml-1">${value}</strong>`;
    el.appendChild(item);
  };

  if (stats && stats.enabled !== undefined) {
    addStat('L2·turns', stats.l2_turns ?? 0);
    addStat('L2·facts', stats.l2_facts ?? 0);
    addStat('L2·events', stats.l2_events ?? 0);
    addStat('L2·archived', stats.l2_archived ?? 0);
    addStat('L2·待压缩', stats.l2_uncompressed ?? 0);
    addStat('L3·cache', stats.l3_cache_hits ?? 0);
    return;
  }

  const total = rows.length;
  const counts = {};
  rows.forEach((r) => { counts[r.kind] = (counts[r.kind] || 0) + 1; });
  addStat('L3 总计', total);
  Object.entries(KIND_LABELS).forEach(([k, label]) => {
    if (counts[k]) addStat(label, counts[k]);
  });
}

function buildMemoryRow(r) {
  const tr = document.createElement('tr');
  tr.dataset.id = r.id;

  const tdId = document.createElement('td');
  tdId.className = 'px-4 py-3 text-sm align-top text-zinc-500 font-mono text-xs';
  tdId.textContent = r.id ?? '';
  tr.appendChild(tdId);

  const tdContent = document.createElement('td');
  tdContent.className = 'px-4 py-3 text-sm align-top min-w-[200px] break-all';
  const memDiv = document.createElement('div');
  memDiv.className = 'max-h-20 overflow-y-auto leading-relaxed text-zinc-800';
  memDiv.textContent = r.content || '';
  tdContent.appendChild(memDiv);
  if (r.score != null) {
    const badge = makeChip(`${(r.score * 100).toFixed(1)}%`, 'bg-purple-100 text-purple-600 ml-1.5');
    tdContent.appendChild(badge);
  }
  tr.appendChild(tdContent);

  const tdKind = document.createElement('td');
  tdKind.className = 'px-4 py-3 text-sm align-top';
  tdKind.appendChild(makeChip(KIND_LABELS[r.kind] || r.kind || '', KIND_COLORS[r.kind] || 'bg-zinc-100 text-zinc-600'));
  tr.appendChild(tdKind);

  const tdUser = document.createElement('td');
  tdUser.className = 'px-4 py-3 text-sm align-top text-zinc-500';
  tdUser.textContent = r.source_user || '';
  tr.appendChild(tdUser);

  const tdTs = document.createElement('td');
  tdTs.className = 'px-4 py-3 text-sm align-top whitespace-nowrap text-zinc-500 text-xs';
  tdTs.textContent = formatTs(r.ts);
  tr.appendChild(tdTs);

  const tdActions = document.createElement('td');
  tdActions.className = 'px-4 py-3 text-sm align-top';
  const makeBtn = (text, colorCls) => {
    const b = document.createElement('button');
    b.className = `border-none px-2.5 py-1 rounded-md text-xs cursor-pointer font-medium mr-1 transition-colors ${colorCls}`;
    b.textContent = text;
    return b;
  };
  const editBtn = makeBtn('编辑', 'bg-blue-50 text-blue-600 hover:bg-blue-100');
  editBtn.addEventListener('click', () => openEditModal(r.id, r.content || ''));
  const delBtn = makeBtn('删除', 'bg-red-50 text-red-600 hover:bg-red-100');
  delBtn.addEventListener('click', () => {
    if (confirm(`确定删除记忆 #${r.id}？此操作不可恢复。`)) deleteMemory(r.id);
  });
  tdActions.appendChild(editBtn);
  tdActions.appendChild(delBtn);
  tr.appendChild(tdActions);

  return tr;
}

function renderMemoryTable(rows) {
  const tbody = $('memory-tbody');
  if (!rows.length) {
    showMemoryHint(_currentQuery ? '搜索无结果' : '暂无记忆');
    return;
  }
  tbody.replaceChildren(...rows.map(buildMemoryRow));
}

async function searchMemory(forcedQuery) {
  const query = (forcedQuery != null ? forcedQuery : $('memory-search-input').value).trim();
  if (!query) { loadMemory(); return; }
  _currentQuery = query;
  showMemoryHint('搜索中…');
  setStatus($('status-memory-mgmt'), '', '');
  try {
    const data = await jsonFetch('/memory/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ query, top_k: 20, threshold: 0.3 }),
    });
    renderMemoryTable(data || []);
    setStatus($('status-memory-mgmt'), `搜索 "${query}"：${(data || []).length} 条结果`, 'ok');
  } catch (e) {
    setStatus($('status-memory-mgmt'), `搜索失败：${e.message}`, 'err');
    showMemoryHint('搜索失败');
  }
}

async function refreshMemoryView() {
  if (_currentQuery) return searchMemory(_currentQuery);
  return loadMemory();
}

// Modal
let _editingId = null;

function openEditModal(id, content) {
  _editingId = id;
  $('modal-title').textContent = '编辑记忆';
  $('modal-editor').value = content || '';
  $('modal-overlay').classList.remove('hidden');
  setStatus($('status-modal'), '', '');
  setTimeout(() => $('modal-editor').focus(), 0);
}

function openAddModal() {
  _editingId = null;
  $('modal-title').textContent = '新增记忆';
  $('modal-editor').value = '';
  $('modal-overlay').classList.remove('hidden');
  setStatus($('status-modal'), '', '');
  setTimeout(() => $('modal-editor').focus(), 0);
}

function closeEditModal() {
  $('modal-overlay').classList.add('hidden');
  _editingId = null;
}

async function saveMemoryEdit() {
  const content = $('modal-editor').value.trim();
  if (!content) {
    setStatus($('status-modal'), '内容不能为空', 'err');
    return;
  }
  const btn = $('btn-modal-save');
  const unlock = lockBtn(btn);
  setStatus($('status-modal'), '保存中…', '');
  try {
    if (_editingId == null) {
      await jsonFetch('/memory/store', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content, kind: 'manual' }),
      });
      showToast('记忆已新增', 'ok');
    } else {
      await jsonFetch(`/memory/${_editingId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content }),
      });
      showToast('记忆已更新', 'ok');
    }
    closeEditModal();
    refreshMemoryView();
  } catch (e) {
    setStatus($('status-modal'), `保存失败：${e.message}`, 'err');
    showToast('保存失败', 'err');
  } finally {
    unlock();
  }
}

async function deleteMemory(id) {
  setStatus($('status-memory-mgmt'), '删除中…', '');
  try {
    await jsonFetch(`/memory/${id}`, { method: 'DELETE' });
    showToast('记忆已删除', 'ok');
    refreshMemoryView();
  } catch (e) {
    setStatus($('status-memory-mgmt'), `删除失败：${e.message}`, 'err');
    showToast('删除失败', 'err');
  }
}

$('btn-reload-memory').addEventListener('click', refreshMemoryView);
$('btn-add-memory').addEventListener('click', openAddModal);
$('btn-search-memory').addEventListener('click', () => searchMemory());
$('memory-search-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') searchMemory(); });
$('btn-modal-cancel').addEventListener('click', closeEditModal);
$('btn-modal-save').addEventListener('click', saveMemoryEdit);
$('modal-overlay').addEventListener('click', (e) => {
  if (e.target === $('modal-overlay')) closeEditModal();
});

$('btn-clear-memory').addEventListener('click', async () => {
  if (!confirm('确定清空全部记忆？此操作不可恢复。')) return;
  const btn = $('btn-clear-memory');
  const unlock = lockBtn(btn);
  try {
    const res = await jsonFetch('/memory/clear', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}) });
    showToast(`已清空 ${res.deleted || 0} 条记忆`, 'ok');
    refreshMemoryView();
  } catch (e) {
    showToast('清空失败', 'err');
    setStatus($('status-memory-mgmt'), `清空失败：${e.message}`, 'err');
  } finally {
    unlock();
  }
});

// L2 操作
async function l2Action(endpoint, label, confirmText) {
  if (confirmText && !confirm(confirmText)) return;
  setStatus($('status-memory-mgmt'), `${label}中…`, '');
  try {
    const res = await jsonFetch(endpoint, { method: 'POST' });
    const parts = [];
    Object.entries(res || {}).forEach(([k, v]) => { if (k !== 'errors') parts.push(`${k}=${JSON.stringify(v)}`); });
    const errs = (res && res.errors) || [];
    if (errs.length) parts.push(`错误: ${errs.join(', ')}`);
    showToast(`${label}完成：${parts.join('，')}`, errs.length ? 'warn' : 'ok');
    setTimeout(refreshMemoryView, 500);
  } catch (e) {
    showToast(`${label}失败：${e.message}`, 'err');
    setStatus($('status-memory-mgmt'), `${label}失败：${e.message}`, 'err');
  }
}

$('btn-mem-stats').addEventListener('click', async () => {
  try {
    const stats = await jsonFetch('/memory/stats');
    renderMemoryStats(stats, []);
    const lines = Object.entries(stats || {}).map(([k, v]) => `${k}: ${JSON.stringify(v)}`);
    setStatus($('status-memory-mgmt'), lines.join(' | '), 'ok');
    showToast('统计已刷新', 'ok');
  } catch (e) {
    showToast(`统计加载失败：${e.message}`, 'err');
    setStatus($('status-memory-mgmt'), `统计加载失败：${e.message}`, 'err');
  }
});
$('btn-mem-compress').addEventListener('click', () => l2Action('/memory/compress', '压缩'));
$('btn-mem-promote').addEventListener('click', () => l2Action('/memory/promote', '晋升'));
$('btn-mem-rebuild').addEventListener('click', () => l2Action('/memory/rebuild-index', '重建索引', '确定从 L2 facts 重建 L3 向量索引？将先清空现有向量库再全量重嵌。'));
$('btn-mem-archive').addEventListener('click', () => l2Action('/memory/archive?before_days=30', '归档'));

// Modal 键盘操作
document.addEventListener('keydown', (e) => {
  if ($('modal-overlay').classList.contains('hidden')) return;
  if (e.key === 'Escape') closeEditModal();
  else if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') saveMemoryEdit();
});

// ====================================================================
// 热重载
// ====================================================================

$('btn-reload-config').addEventListener('click', async () => {
  if (!confirm('确定热重载？将停止当前直播/自言自语，重建所有插件。')) return;
  const btn = $('btn-reload-config');
  const unlock = lockBtn(btn);
  try {
    const res = await jsonFetch('/config/reload', { method: 'POST' }, 60000);
    const plugins = (res.plugins || []).length;
    showToast(`重载成功：${plugins} 个插件已就绪`, 'ok');
    tabLoaded.clear();
    activateTab(currentTab() || 'live');
  } catch (e) {
    showToast(`重载失败：${e.message}`, 'err');
  } finally {
    unlock();
  }
});

// ====================================================================
// 启动
// ====================================================================

activateTab('live');
