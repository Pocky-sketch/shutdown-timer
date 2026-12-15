/* 定时关机 —— 界面逻辑（pywebview / WebView2） */

const $ = (id) => document.getElementById(id);
const RING_C = 2 * Math.PI * 104;
const VERB = { shutdown: "关机", restart: "重启", sleep: "睡眠" };

let state = null;
let ui = { hours: 0, minutes: 30, protect: true, action: "shutdown", theme: "system" };
let saveTimer = null;

function api() { return window.pywebview.api; }

function clamp(v, lo, hi) { return Math.min(hi, Math.max(lo, v)); }

function fmt(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = String(Math.floor(sec / 3600)).padStart(2, "0");
  const m = String(Math.floor((sec % 3600) / 60)).padStart(2, "0");
  const s = String(sec % 60).padStart(2, "0");
  return `${h}:${m}:${s}`;
}

function clock(d) {
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function uiTotal() {
  return Math.max(0, (ui.hours | 0) * 3600 + (ui.minutes | 0) * 60);
}

/* ───────── 渲染 ───────── */

function renderRing() {
  const s = state;
  let remaining, total;
  if (s && s.running) {
    remaining = s.ends_at ? Math.max(0, Math.ceil(s.ends_at - Date.now() / 1000))
                          : (s.remaining || 0);
    total = s.phase_total || s.total || 1;
  } else if (s && s.message_kind === "done") {
    remaining = 0;
    total = 1;
  } else {
    remaining = total = uiTotal();
  }
  $("ring-time").textContent = fmt(remaining);
  const p = total > 0 ? Math.min(1, remaining / total) : 1;
  const el = $("ring-fill");
  el.style.strokeDasharray = String(RING_C);
  el.style.strokeDashoffset = String(RING_C * (1 - p));
}

function setMode(mode) {
  if (document.documentElement.dataset.mode !== mode) {
    document.documentElement.dataset.mode = mode;
  }
}

function idleHint() {
  const total = uiTotal();
  if (total <= 0) return "请设置时长";
  const d = new Date(Date.now() + total * 1000);
  return `预计 ${clock(d)} ${VERB[ui.action] || "关机"}`;
}

function render() {
  const s = state;
  if (!s) return;

  const theme = (s.config && s.config.theme) || ui.theme;
  ui.theme = theme;
  applyTheme(theme, !!s.system_dark);

  const running = !!s.running;

  // 锁定/解锁输入
  setLocked(running);

  // 环形模式（换色）
  let mode = "idle";
  if (running) mode = s.grace ? "grace" : s.postpone ? "postpone" : "running";
  else if (s.message_kind === "done") mode = "grace";
  setMode(mode);

  const verb = VERB[s.action] || "关机";

  if (running) {
    $("ring-label").textContent = s.grace ? "即将执行 · 可取消"
      : s.postpone ? "使用中 · 已顺延" : "剩余时间";
    $("hint").textContent = s.ends_at
      ? `将于 ${clock(new Date(s.ends_at * 1000))} ${verb}` : "";
    $("btn-start").textContent = "计时中…";
    $("btn-start").disabled = true;
    $("btn-cancel").disabled = false;
    $("btn-cancel").textContent = `取消${verb}`;
  } else {
    $("ring-label").textContent = s.message_kind === "done" ? "已执行" : "定时时长";
    $("hint").textContent = s.message_kind === "done" ? "" : idleHint();
    $("btn-start").textContent = "开始计时";
    $("btn-start").disabled = false;
    $("btn-cancel").disabled = true;
    $("btn-cancel").textContent = "取消关机";
  }

  const msg = $("msg");
  msg.textContent = s.message || "";
  msg.dataset.level = s.message_level || "idle";

  renderRing();
}

function applyTheme(theme, systemDark) {
  const eff = theme === "system" ? (systemDark ? "dark" : "light") : theme;
  document.documentElement.dataset.theme = eff;
  const btn = $("btn-theme");
  const map = { system: "跟随系统", light: "浅色", dark: "深色" };
  btn.title = `主题：${map[theme] || "跟随系统"}（点击切换）`;
  btn.textContent = theme === "system" ? "◐" : theme === "dark" ? "☾" : "☀";
}

function syncInputs() {
  $("hours").value = String(ui.hours);
  $("minutes").value = String(ui.minutes);
  $("protect").checked = !!ui.protect;
  document.querySelectorAll(".seg").forEach((seg) => {
    seg.classList.toggle("on", seg.dataset.action === ui.action);
  });
  document.querySelectorAll(".chip").forEach((chip) => {
    chip.classList.toggle("on",
      +chip.dataset.h === ui.hours && +chip.dataset.m === ui.minutes);
  });
}

function setLocked(locked) {
  $("hours").disabled = locked;
  $("minutes").disabled = locked;
  $("protect").disabled = locked;
  $("protect-row").classList.toggle("disabled", locked);
  document.querySelectorAll(".chip").forEach((c) => { c.disabled = locked; });
  document.querySelectorAll(".seg").forEach((c) => { c.disabled = locked; });
  document.querySelectorAll(".step").forEach((c) => { c.disabled = locked; });
}

/* ───────── 状态应用 ───────── */

function applyState(s) {
  if (!s) return;
  const wasRunning = !!(state && state.running);
  state = s;

  if (s.running) {
    ui.action = s.action;
    ui.protect = !!s.protect;
    if (s.total > 0) {
      ui.hours = Math.floor(s.total / 3600);
      ui.minutes = Math.floor((s.total % 3600) / 60);
    }
  }
  if (!wasRunning || !s.running) syncInputs();
  render();
}

function scheduleSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    try {
      api().set_prefs({
        hours: ui.hours, minutes: ui.minutes,
        protect: ui.protect, action: ui.action,
      }).catch(() => {});
    } catch (e) { /* 无 api（调试）时忽略 */ }
  }, 300);
}

function setTime(h, m) {
  ui.hours = clamp(h | 0, 0, 24);
  ui.minutes = clamp(m | 0, 0, 59);
  syncInputs();
  render();
  scheduleSave();
}

function bump(field, d) {
  if (field === "hours") ui.hours = clamp(ui.hours + d, 0, 24);
  else ui.minutes = clamp(ui.minutes + d, 0, 59);
  syncInputs();
  render();
  scheduleSave();
}

function onInput() {
  const h = parseInt($("hours").value, 10);
  const m = parseInt($("minutes").value, 10);
  ui.hours = clamp(isNaN(h) ? 0 : h, 0, 24);
  ui.minutes = clamp(isNaN(m) ? 0 : m, 0, 59);
  syncInputs();
  render();
  scheduleSave();
}

/* ───────── 操作 ───────── */

async function startTimer() {
  try {
    const r = await api().start(ui.hours, ui.minutes, ui.protect, ui.action);
    if (r && r.state) applyState(r.state);
  } catch (e) { /* ignore */ }
}

async function cycleTheme() {
  const order = ["system", "light", "dark"];
  const next = order[(order.indexOf(ui.theme) + 1) % order.length];
  try {
    const r = await api().set_theme(next);
    ui.theme = r.theme;
    if (state && state.config) state.config.theme = r.theme;
    applyTheme(r.theme, state ? !!state.system_dark : false);
  } catch (e) { /* ignore */ }
}

/* ───────── 事件绑定 ───────── */

function bind() {
  // 标题栏拖动（只允许标题栏，不拦截按钮）
  const bar = $("titlebar");
  let drag = null;
  bar.addEventListener("mousedown", (e) => {
    if (e.button !== 0 || e.target.closest("button")) return;
    drag = { dx: e.clientX, dy: e.clientY };
  });
  window.addEventListener("mousemove", (e) => {
    if (!drag) return;
    const x = Math.round(e.screenX - drag.dx);
    const y = Math.round(e.screenY - drag.dy);
    try { window.pywebview._jsApiCallback("pywebviewMoveWindow", [x, y], "move"); }
    catch (err) { /* 非 pywebview 环境 */ }
  });
  window.addEventListener("mouseup", () => { drag = null; });

  $("btn-theme").addEventListener("click", cycleTheme);
  $("btn-min").addEventListener("click", () => { try { api().hide_window(); } catch (e) {} });
  $("btn-close").addEventListener("click", () => { try { api().close_clicked(); } catch (e) {} });

  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (state && state.running) return;
      setTime(+chip.dataset.h, +chip.dataset.m);
    });
  });

  document.querySelectorAll(".step").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (state && state.running) return;
      bump(btn.dataset.field, +btn.dataset.d);
    });
  });

  ["hours", "minutes"].forEach((field) => {
    const el = $(field);
    el.addEventListener("change", onInput);
    el.addEventListener("wheel", (e) => {
      e.preventDefault();
      if (state && state.running) return;
      bump(field, e.deltaY < 0 ? 1 : -1);
    }, { passive: false });
  });

  document.querySelectorAll(".seg").forEach((seg) => {
    seg.addEventListener("click", () => {
      if (state && state.running) return;
      ui.action = seg.dataset.action;
      syncInputs();
      render();
      scheduleSave();
    });
  });

  $("protect").addEventListener("change", () => {
    ui.protect = $("protect").checked;
    scheduleSave();
  });

  $("btn-start").addEventListener("click", startTimer);
  $("btn-cancel").addEventListener("click", () => {
    try { api().cancel().then((r) => r && r.state && applyState(r.state)).catch(() => {}); }
    catch (e) { /* ignore */ }
  });

  document.addEventListener("contextmenu", (e) => e.preventDefault());
}

/* ───────── 启动 ───────── */

function waitApi() {
  return new Promise((resolve) => {
    if (window.pywebview && window.pywebview.api) return resolve();
    window.addEventListener("pywebviewready", () => resolve(), { once: true });
    setTimeout(resolve, 8000);
  });
}

async function poll() {
  try {
    const st = await api().get_state();
    applyState(st);
  } catch (e) { /* ignore */ }
}

async function boot() {
  bind();
  await waitApi();
  try {
    const st = await api().get_state();
    if (st && st.config) {
      ui.hours = st.config.hours;
      ui.minutes = st.config.minutes;
      ui.protect = !!st.config.protect;
      ui.action = st.config.action;
      ui.theme = st.config.theme || "system";
    }
    syncInputs();
    applyState(st);
  } catch (e) { /* ignore */ }
  try { api().ping({ w: innerWidth, h: innerHeight, dpr: devicePixelRatio }); } catch (e) {}
  setInterval(poll, 500);
  setInterval(() => { if (state && state.running) renderRing(); }, 200);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
