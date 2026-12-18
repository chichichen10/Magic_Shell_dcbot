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
const selected = () => [...document.querySelectorAll("#channels input:checked")].map(c => c.value);
function message(text, error = false) {
  el("message").textContent = text;
  el("message").classList.toggle("error", error);
}
function count() {
  el("count").textContent = "已選 " + selected().length + " 個";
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
  schedule(data);
  el("channels").replaceChildren();
  for (const c of data.channels) {
    const row = document.createElement("label");
    row.className = "channel";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = c.id;
    box.checked = cfg.channels.includes(c.id);
    const label = document.createElement("span");
    label.textContent = [c.category, c.name].filter(Boolean).join(" / ");
    const info = document.createElement("small");
    info.textContent = c.people + " 人" + (c.permitted ? "" : " · 權限不足，將跳過");
    row.append(box, label, info);
    el("channels").append(row);
  }
  if (!data.channels.length) el("channels").textContent = "沒有可選的語音頻道";
  count();
  dirty = false;
  el("summary").textContent = cfg.enabled ? "已套用排程" : "不會自動加入頻道";
  el("workspace").hidden = false;
  if (changed) resetLogs();
  if (el("unlock")) el("unlock").hidden = true;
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
    listen_seconds: el("listenSeconds").valueAsNumber});
};
const feed = el("log");
function filterLogs() {
  const mode = el("filter").value;
  for (const row of feed.children) {
    row.hidden = mode !== "all" && !row.classList.contains(mode === "errors" ? "alert" : "voice");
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
    if (data.reset) feed.replaceChildren();
    const ids = new Set(data.ids);
    for (const item of [...feed.children]) {
      if (!ids.has(item.dataset.id)) item.remove();
    }
    for (const entry of data.rows) {
      const item = document.createElement("article");
      item.dataset.id = entry.id;
      item.classList.toggle("voice", entry.voice);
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
