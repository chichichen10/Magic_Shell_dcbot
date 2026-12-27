"use strict";
const el = id => document.getElementById(id);
let password = "", guild = "", dirty = false;
let nextAt = null, unit = 60, polling = false, version = 0;
const taipei = new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei", month: "2-digit", day: "2-digit", hour: "2-digit",
  minute: "2-digit", second: "2-digit", hourCycle: "h23"
});
function countdown() {
  if (nextAt === null) return;
  const left = Math.max(0, Math.ceil((nextAt - Date.now()) / 1000));
  const parts = [Math.floor(left / 60) % 60, left % 60];
  if (left >= 3600) parts.unshift(Math.floor(left / 3600));
  el("countdown").textContent = left ? parts.map(n => String(n).padStart(2, "0")).join(":") : "檢查中";
}
function schedule(data) {
  el("residentStatus").textContent = data.resident || "";
  for (const c of data.channels) {
    const info = el("people-" + c.id);
    if (info) info.textContent = c.people + " 人" + (c.permitted ? "" : " · 權限不足");
  }
  nextAt = data.next_at;
  el("nextTime").textContent = data.running ? "本輪進行中" :
    nextAt == null ? "尚未排程" : taipei.format(nextAt);
  el("countdown").textContent = "--:--";
  el("lastRun").textContent = data.last ? "上次結果 · " + data.last : "";
  el("status").textContent = data.settings.enabled ? "排程已啟用" : "排程關閉";
  el("status").classList.toggle("on", data.settings.enabled);
  countdown();
}
function showRange(low, high, scale) {
  unit = scale;
  el("unit").value = String(unit);
  for (const [id, seconds] of [["low", low], ["high", high]]) {
    const input = el(id);
    input.min = unit === 1 ? 1 : 0.016666;
    input.max = 86400 / unit;
    input.step = unit === 1 ? "1" : "any";
    input.value = Number.isFinite(seconds) ? Number((seconds / unit).toFixed(6)) : "";
  }
}
const seconds = id => Math.round(el(id).valueAsNumber * unit);
el("unit").onchange = () => showRange(seconds("low"), seconds("high"), Number(el("unit").value));
const selected = (kind = "allowed") =>
  [...document.querySelectorAll("#channels input." + kind + ":checked")].map(c => c.value);
function message(text, error = false) {
  el("message").textContent = text;
  el("message").classList.toggle("error", error);
}
function count() {
  el("count").textContent = "插嘴 " + selected().length + " · 常駐 " + selected("resident").length;
}
function render(data) {
  const changed = guild !== data.guild;
  guild = data.guild;
  el("guild").replaceChildren(...data.guilds.map(g => new Option(g.name, g.id)));
  el("guild").value = guild;
  const cfg = data.settings;
  el("enabled").checked = cfg.enabled;
  el("minimum").value = cfg.minimum;
  el("listenSeconds").value = cfg.listen_seconds;
  showRange(cfg.min_seconds, cfg.max_seconds, cfg.min_seconds % 60 || cfg.max_seconds % 60 ? 1 : 60);
  el("channels").replaceChildren();
  for (const c of data.channels) {
    const row = document.createElement("div");
    row.className = "channel";
    const label = document.createElement("span");
    label.textContent = [c.category, c.name].filter(Boolean).join(" / ");
    const info = document.createElement("small");
    info.id = "people-" + c.id;
    label.append(info);
    row.append(label);
    function toggle(kind, title, checked) {
      const field = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.className = kind;
      input.value = c.id;
      input.checked = checked;
      input.setAttribute("aria-label", c.name + " " + title);
      field.append(input, title);
      row.append(field);
      return input;
    }
    const allowed = toggle("allowed", "插嘴", cfg.channels.includes(c.id));
    const resident = toggle("resident", "常駐", cfg.resident_channels.includes(c.id));
    resident.disabled = !allowed.checked;
    allowed.oninput = () => {
      resident.disabled = !allowed.checked;
      if (!allowed.checked) resident.checked = false;
    };
    el("channels").append(row);
  }
  schedule(data);
  if (!data.channels.length) el("channels").textContent = "沒有可選的語音頻道";
  count();
  dirty = false;
  el("summary").textContent = cfg.enabled ? "已套用排程" : "不會自動加入頻道";
  el("workspace").hidden = false;
  if (changed) resetLogs();
  if (el("unlock")) el("unlock").hidden = true;
  syncBalance();
}
async function load(id, changes, silent = false) {
  if (!silent) {
    version++;
    el("fields").disabled = true;
  }
  const requestVersion = version;
  const headers = {"X-Voice-Dashboard": "1", "Content-Type": "application/json"};
  if (password) headers.Authorization = "Bearer " + password;
  try {
    const res = await fetch("/api/voice" + (id ? "?guild=" + encodeURIComponent(id) : ""), {
      headers, method: changes ? "PUT" : "GET", body: JSON.stringify(changes), cache: "no-store",
      signal: AbortSignal.timeout(10000)
    });
    const data = await res.json();
    if (requestVersion !== version) return;
    if (!res.ok) throw new Error(data.error);
    if (silent) {
      schedule(data);
      return;
    }
    render(data);
    message(changes ? "設定已儲存。" : "");
  } catch (err) {
    if (requestVersion !== version) return;
    if (silent) {
      el("lastRun").textContent = "暫時無法同步，時間可能已變更。";
      return;
    }
    el("guild").value = guild;
    message(err.message, true);
    if (!guild && !el("unlock")) el("message").append(" 請稍後重載頁面。");
  } finally {
    if (!silent) el("fields").disabled = false;
  }
}
async function syncSchedule() {
  if (!guild || polling || el("fields").disabled || document.hidden) return;
  polling = true;
  try { await load(guild, undefined, true); } finally { polling = false; }
}
setInterval(countdown, 1000);
setInterval(syncSchedule, 5000);
document.addEventListener("visibilitychange", syncSchedule);
function refresh(id) {
  if (!dirty || confirm("要放棄尚未儲存的變更嗎？")) load(id);
  else el("guild").value = guild;
}
el("settings").oninput = event => {
  if (event.target.id === "guild") return;
  dirty = true;
  count();
  el("summary").textContent = "變更尚未儲存";
  message("");
};
el("settings").onsubmit = event => {
  event.preventDefault();
  const enabled = el("enabled").checked, channels = selected();
  if (enabled && !channels.length) return message("啟用前請至少勾選一個頻道。", true);
  const min_seconds = seconds("low"), max_seconds = seconds("high");
  if (min_seconds > max_seconds) return message("最短間隔不得大於最長間隔。", true);
  load(guild, {enabled, channels, minimum: el("minimum").valueAsNumber, min_seconds, max_seconds,
    resident_channels: selected("resident"), listen_seconds: el("listenSeconds").valueAsNumber});
};
const feed = el("log");
const usd = amount => "$" + amount.toFixed(8);
const quantity = value => value.toLocaleString("zh-TW", {maximumFractionDigits: 2});
let balanceFetching = false;
async function syncBalance() {
  if (!guild || balanceFetching || document.hidden) return;
  balanceFetching = true;
  const headers = {"X-Voice-Dashboard": "1"};
  if (password) headers.Authorization = "Bearer " + password;
  try {
    const res = await fetch("/api/voice/balance", {headers, cache: "no-store", signal: AbortSignal.timeout(10000)});
    if (!res.ok) throw new Error();
    const data = await res.json();
    const amount = data.balance === null ? null : Number(data.balance);
    el("fishBalance").textContent = amount !== null && Number.isFinite(amount) ?
      "$" + amount.toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 6}) : "--";
    const errors = {not_configured: "未設定 API 金鑰", unauthorized: "API 金鑰無法查詢餘額",
      rate_limited: "查詢頻率受限，稍後重試", unavailable: "暫時無法取得餘額"};
    const updated = data.checked_at ? "上次更新 " + taipei.format(data.checked_at) : "尚未取得";
    el("fishBalanceStatus").textContent = data.error ? (errors[data.error] || "暫時無法取得餘額") +
      (data.checked_at ? " · " + updated : "") : updated + " · 每 60 秒查詢";
  } catch {
    el("fishBalanceStatus").textContent = "暫時無法同步，稍後重試";
  } finally {
    balanceFetching = false;
  }
}
setInterval(syncBalance, 60000);
document.addEventListener("visibilitychange", syncBalance);
function renderCost(cost) {
  if (!cost) {
    el("costNote").textContent = "暫時無法同步費用，將自動重試。";
    return;
  }
  el("costMonth").textContent = cost.month + " · 台灣時間";
  el("costTotal").textContent = usd(cost.total);
  const labels = {input_tokens: "輸入 tokens", cached_tokens: "快取 tokens", output_tokens: "輸出 tokens",
    tokens: "tokens", audio_seconds: "秒", utf8_bytes: "UTF-8 bytes"};
  el("costRows").replaceChildren(...cost.rows.map(row => {
    const line = document.createElement("div");
    line.className = "row cost-row";
    const info = document.createElement("div");
    const name = document.createElement("span");
    name.textContent = row.label;
    const usage = document.createElement("small");
    const parts = Object.entries(row.metrics).map(([key, value]) => quantity(value) + " " + labels[key]);
    if (row.calls !== null) parts.unshift(quantity(row.calls) + " 次");
    if (row.unpriced) parts.push(row.unpriced + " 次費用未知");
    usage.textContent = parts.join(" · ");
    const price = document.createElement("strong");
    price.textContent = row.cost === null || (row.calls > 0 && row.unpriced === row.calls) ?
      "待核對" : usd(row.cost);
    info.append(name, usage);
    line.append(info, price);
    return line;
  }));
  const hasLegacy = cost.rows.some(row => row.api === "legacy");
  el("costLabel").textContent = hasLegacy || cost.unpriced ? "本月已估算 API 費用" : "本月 API 費用";
  el("costNote").textContent = "全 Bot · USD 估算" +
    (hasLegacy ? " · 舊紀錄只有總 tokens，費用待核對" : "") +
    (cost.unpriced ? " · 有 " + cost.unpriced + " 次費用未知" : "");
}
function filterLogs() {
  const mode = el("filter").value;
  for (const row of feed.children) {
    row.hidden = mode !== "all" && !(mode === "errors" ? row.classList.contains("alert") :
      mode === "voice" ? row.classList.contains("voice") :
      mode === "api" ? row.classList.contains("api") : row.dataset.api === mode);
  }
  if (el("follow").checked) feed.scrollTop = feed.scrollHeight;
}
el("filter").onchange = el("follow").onchange = filterLogs;
feed.onscroll = () => {
  if (feed.scrollHeight - feed.clientHeight - feed.scrollTop > 24) el("follow").checked = false;
};
let fetching = false, logVersion = 0;
function resetLogs() {
  logVersion++;
  feed.replaceChildren();
  el("sync").textContent = "連線中";
  el("follow").checked = true;
  syncLogs();
}
el("scope").onchange = resetLogs;
async function syncLogs() {
  if (!guild || fetching || document.hidden) return;
  fetching = true;
  const current = logVersion;
  const params = new URLSearchParams({guild, scope: el("scope").value, after: feed.lastElementChild?.dataset.id || ""});
  const headers = {"X-Voice-Dashboard": "1"};
  if (password) headers.Authorization = "Bearer " + password;
  try {
    const res = await fetch("/api/voice/logs?" + params, {
      headers, cache: "no-store", signal: AbortSignal.timeout(8000)
    });
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (current !== logVersion) return;
    renderCost(data.cost);
    if (data.reset) feed.replaceChildren();
    const ids = new Set(data.ids);
    for (const item of [...feed.children]) {
      if (!ids.has(item.dataset.id)) item.remove();
    }
    for (const entry of data.rows) {
      const item = document.createElement("article");
      item.dataset.id = entry.id;
      item.classList.toggle("voice", entry.voice);
      item.classList.toggle("api", Boolean(entry.api));
      item.dataset.api = entry.api || "";
      item.classList.toggle("alert", ["WARNING", "ERROR", "CRITICAL"].includes(entry.level));
      const heading = document.createElement("b");
      heading.textContent = [taipei.format(entry.at), entry.source, entry.stage, entry.level].filter(Boolean).join(" · ");
      item.append(heading, entry.text);
      feed.append(item);
    }
    filterLogs();
    el("sync").textContent = "已同步 " + taipei.format(Date.now()).slice(-8);
  } catch {
    if (current === logVersion) el("sync").textContent = "連線中斷，重試中";
  } finally {
    fetching = false;
    if (current !== logVersion) syncLogs();
  }
}
setInterval(syncLogs, 2000);
document.addEventListener("visibilitychange", syncLogs);
el("refresh").onclick = () => refresh(guild);
el("guild").onchange = event => refresh(event.target.value);
if (el("unlock")) {
  el("unlock").onsubmit = event => {
    event.preventDefault();
    password = el("password").value;
    el("password").value = "";
    load();
  };
} else load();
