"use strict";
const $ = (id) => document.getElementById(id);
let data = { days: {}, monthly: [] };
let selected = null;

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-SP-Web": "1" },
    body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  const json = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(json.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.gate = !!json.need_app_password;
    throw err;
  }
  return json;
}

function msg(text, bad = false) {
  const el = $("msg");
  el.textContent = text;
  el.className = "msg" + (bad ? " bad" : "");
}

function show(view) {
  for (const id of ["gate", "login", "otp", "dash"]) $(id).hidden = id !== view;
  $("who").hidden = view !== "dash";
}

async function busy(button, fn) {
  button.disabled = true;
  try { await fn(); }
  catch (e) {
    if (e.gate && view() !== "gate") return show("gate");
    if (e.status === 401 && view() === "dash") { alert(e.message); return refresh(); }
    if (view() === "dash") msg(e.message, true); else alert(e.message);
  } finally { button.disabled = false; }
}
const view = () => ["gate", "login", "otp", "dash"].find((id) => !$(id).hidden);

// ---- dates (Singapore time) ----
const sgToday = () => new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 10);
function addDays(iso, n) {
  const d = new Date(iso + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + n);
  return d.toISOString().slice(0, 10);
}
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const fmt = (v, digits = 2) => (v == null ? "–" : v.toFixed(digits));
const SLOTS = Array.from({ length: 48 }, (_, i) =>
  `${String(Math.floor(i / 2)).padStart(2, "0")}:${i % 2 ? "30" : "00"}`);

// ---- charts ----
function barChart(el, items, { labelEvery = 1, onClick } = {}) {
  const W = 1000, H = 260, L = 44, B = 26, T = 10;
  const max = Math.max(0, ...items.map((i) => i.value ?? 0)) || 1;
  const step = niceStep(max / 4);
  const top = Math.ceil(max / step) * step;
  const bw = (W - L) / Math.max(items.length, 1);
  const y = (v) => T + (H - T - B) * (1 - v / top);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img">`;
  for (let v = 0; v <= top + 1e-9; v += step) {
    svg += `<line x1="${L}" x2="${W}" y1="${y(v)}" y2="${y(v)}"/>` +
      `<text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${+v.toFixed(3)}</text>`;
  }
  items.forEach((it, i) => {
    const x = L + i * bw;
    if (it.value != null) {
      const h = Math.max(y(0) - y(it.value), it.value > 0 ? 1 : 0);
      svg += `<rect class="bar ${it.cls || ""}" data-i="${i}" x="${x + bw * 0.12}" y="${y(0) - h}" ` +
        `width="${bw * 0.76}" height="${h}"><title>${esc(it.title)}</title></rect>`;
    }
    if (i % labelEvery === 0) {
      svg += `<text x="${x + bw / 2}" y="${H - 8}" text-anchor="middle">${esc(it.label)}</text>`;
    }
  });
  el.innerHTML = svg + "</svg>";
  if (onClick) el.querySelectorAll("rect.bar").forEach((r) =>
    r.addEventListener("click", () => onClick(items[+r.dataset.i])));
}
function niceStep(raw) {
  const p = 10 ** Math.floor(Math.log10(raw || 1));
  return [1, 2, 2.5, 5, 10].map((m) => m * p).find((s) => s >= raw) || p * 10;
}
const empty = (el, text) => { el.innerHTML = `<div class="empty">${text}</div>`; };

// ---- render ----
function dayList() {
  const keys = Object.keys(data.days).sort();
  if (!keys.length) return [];
  const range = +$("range").value;
  const end = sgToday();
  let start = range ? addDays(end, -(range - 1)) : keys[0];
  const out = [];
  for (let d = start; d <= end; d = addDays(d, 1)) out.push(d);
  return out;
}

function render() {
  const days = dayList();
  const withData = days.filter((d) => data.days[d] && data.days[d].total != null &&
    (Object.keys(data.days[d].slots || {}).length || data.days[d].src === "csv-day"));
  const totals = withData.map((d) => data.days[d].total);
  const sum = totals.reduce((a, b) => a + b, 0);
  $("s-total").textContent = withData.length ? `${fmt(sum)} kWh` : "–";
  const full = withData.filter((d) => data.days[d].settled || data.days[d].src !== "api");
  $("s-avg").textContent = full.length
    ? `${fmt(full.reduce((a, d) => a + data.days[d].total, 0) / full.length)} kWh` : "–";
  const maxDay = withData.reduce((m, d) => (!m || data.days[d].total > data.days[m].total ? d : m), null);
  $("s-max").textContent = maxDay ? `${fmt(data.days[maxDay].total)} kWh（${maxDay.slice(5)}）` : "–";
  $("s-last").textContent = lastReading() || "–";

  if (!withData.length) {
    empty($("daily"), "还没有数据。点上面的“拉取”。新开的账户可能要过几天才有读数。");
  } else {
    barChart($("daily"), days.map((d) => {
      const day = data.days[d];
      const ok = withData.includes(d);
      const partial = ok && day.src === "api" && !day.settled;
      return {
        date: d, label: d.slice(5), value: ok ? day.total : null,
        cls: d === selected ? "sel" : partial ? "dim" : "",
        title: ok ? `${d}：${fmt(day.total)} kWh${partial ? "（可能还没出全）" : ""}` : `${d}：无数据`,
      };
    }), { labelEvery: Math.ceil(days.length / 15), onClick: (it) => selectDay(it.date) });
  }
  if (!selected || !data.days[selected]) selected = withData[withData.length - 1] || null;
  renderDay();
  renderMonthly();
}

function lastReading() {
  const keys = Object.keys(data.days).sort().reverse();
  for (const k of keys) {
    const slots = Object.keys(data.days[k].slots || {}).sort();
    if (slots.length) return `${k} ${slots[slots.length - 1]}`;
  }
  return "";
}

function renderDay() {
  const day = selected && data.days[selected];
  $("day-title").textContent = selected ? `半小时明细：${selected}` : "半小时明细";
  if (!day || !Object.keys(day.slots || {}).length) {
    return empty($("halfhour"), day ? "这天只有日总量，没有半小时明细。" : "选一天看明细。");
  }
  barChart($("halfhour"), SLOTS.map((t) => {
    const v = day.slots[t];
    return { label: t, value: v ?? null, title: `${selected} ${t}：${v == null ? "无数据" : fmt(v, 3) + " kWh"}` };
  }), { labelEvery: 4 });
}

function renderMonthly() {
  const rows = (data.monthly || []).filter((m) => m.period);
  $("monthly-card").hidden = !rows.length;
  if (!rows.length) return;
  barChart($("monthly"), rows.map((m) => ({
    label: m.period.slice(0, 7), value: m.kwh,
    title: `${m.period}：${m.kwh == null ? m.status || "无数据" : fmt(m.kwh, 0) + " kWh"}`,
  })));
}

function selectDay(d) { selected = d; render(); }
function moveDay(n) {
  const keys = Object.keys(data.days).sort();
  const i = keys.indexOf(selected);
  if (i >= 0 && keys[i + n]) selectDay(keys[i + n]);
}

async function refresh() {
  try {
    data = await api("/api/data");
  } catch (e) { if (e.gate) return show("gate"); alert(e.message); return; }
  if (data.logged_in) {
    $("account").textContent = `账户 ${data.account}`;
    show("dash");
    render();
  } else show(data.pending_otp ? "otp" : "login");
}

// ---- events ----
$("gate-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  busy(ev.submitter, async () => {
    await api("/api/app-login", { password: ev.target.password.value });
    ev.target.password.value = "";
    await refresh();
  });
});
$("import-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  busy(ev.submitter, async () => {
    await api("/api/session-import", { blob: ev.target.blob.value });
    ev.target.blob.value = "";
    await afterLogin();
  });
});
$("session-export").addEventListener("click", (ev) => busy(ev.target, async () => {
  const r = await api("/api/session-export", {});
  $("session-blob").value = JSON.stringify(r);
  $("session-card").hidden = false;
  $("session-blob").select();
  try { await navigator.clipboard.writeText($("session-blob").value); msg("登录凭证已复制"); } catch { msg("请手动复制下面的登录凭证"); }
}));
$("login-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const form = new FormData(ev.target);
  busy(ev.submitter, async () => {
    const r = await api("/api/login", Object.fromEntries(form));
    ev.target.password.value = "";
    if (r.step === "otp") show("otp"); else await afterLogin();
  });
});
$("otp-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  busy(ev.submitter, async () => {
    await api("/api/otp", { code: ev.target.code.value });
    ev.target.code.value = "";
    await afterLogin();
  });
});
async function afterLogin() {
  await refresh();
  if (!Object.keys(data.days).length) $("fetch").click();
}
$("otp-cancel").addEventListener("click", () => api("/api/logout", {}).then(refresh));
$("logout").addEventListener("click", () => {
  if (!confirm("退出后要重新输入密码和验证码。已拉取的用电数据会保留。")) return;
  $("session-blob").value = ""; $("session-card").hidden = true;
  api("/api/logout", {}).then(refresh);
});
$("fetch").addEventListener("click", (ev) => busy(ev.target, async () => {
  msg("正在从 SP 拉取，每天一个请求，请稍等…");
  const r = await api("/api/fetch", { days: +$("fetch-days").value, force: $("force").checked });
  data = await api("/api/data");
  render();
  msg(`拉取了 ${r.fetched} 天，跳过已完整的 ${r.skipped} 天` + (r.errors.length ? `；出错：${r.errors.join("；")}` : ""), r.errors.length > 0);
}));
$("import").addEventListener("click", (ev) => busy(ev.target, async () => {
  msg("正在下载 SP 的 CSV 导出…");
  const r = await api("/api/import", {});
  data = await api("/api/data");
  render();
  const part = (v) => (typeof v === "number" ? `${v} 条` : v);
  msg(`半小时：${part(r.hour)}；每日：${part(r.day)}；每月：${part(r.monthly)}`);
}));
$("range").addEventListener("change", render);
$("prev").addEventListener("click", () => moveDay(-1));
$("next").addEventListener("click", () => moveDay(1));

refresh();
