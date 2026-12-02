"use strict";
// TUM Study Helper — local web UI. All Moodle/Artemis content is untrusted data:
// it is only ever inserted as text (never innerHTML), and links are limited to http(s).

// ---------------------------------------------------------------- token & api

const TOKEN_KEY = "moodle-ui-token";
(function takeToken() {
  const match = location.hash.match(/^#t=([\w-]+)/);
  if (match) {
    try { sessionStorage.setItem(TOKEN_KEY, match[1]); } catch (e) { window.__token = match[1]; }
    history.replaceState(null, "", location.pathname + "#/");
  }
})();
// Opened from another device through `tailscale serve`: there is no launch token; the server
// checks the Tailscale login instead, so any non-empty value lets the page run.
const VIA_TAILNET = !["127.0.0.1", "localhost"].includes(location.hostname);
function token() {
  let stored = "";
  try { stored = sessionStorage.getItem(TOKEN_KEY) || ""; } catch (e) { /* in-memory fallback */ }
  return stored || window.__token || (VIA_TAILNET ? "tailnet" : "");
}

// Hold one open request while this page is open. Started from the desktop shortcut, the
// helper quits about 20 s after the last such connection ends, i.e. its last tab closed (a reload reconnects sooner).
(function stayAlive() {
  let wait = 1000;
  const connect = () => {
    if (!token()) return;
    fetch("/api/alive", { headers: { "X-UI-Token": token() }, cache: "no-store" })
      .then(response => {
        if (response.status === 403) return "stop";  // an old page from an earlier start
        if (!response.ok || !response.body) throw new Error("alive");
        wait = 1000;
        const reader = response.body.getReader();
        const drain = () => reader.read().then(({ done }) => (done ? null : drain()));
        return drain();
      })
      .catch(() => null)
      .then(result => {
        if (result === "stop") return;
        setTimeout(connect, wait);
        wait = Math.min(wait * 2, 30000);
      });
  };
  connect();
})();

// Pick up updates without closing anything: the server reports a new "boot" after it restarted
// itself for changed program files, and a new "web" when the page files changed on disk.
// An older helper has no /api/version (404) and is simply left alone.
function safeToReload() {
  // TODO(human): return false while a reload would lose something the user is doing right now.
  return true;
}

(function watchVersion() {
  let known = null;
  const check = () => {
    if (!token() || document.hidden) return;
    fetch("/api/version", { headers: { "X-UI-Token": token() }, cache: "no-store" })
      .then(response => (response.ok ? response.json() : null))
      .then(info => {
        if (!info || typeof info.boot !== "string" || typeof info.web !== "string") return;
        const seen = info.boot + "/" + info.web;
        if (known === null) known = seen;
        else if (seen !== known && safeToReload()) location.reload();  // not safe: try again next time
      })
      .catch(() => null);  // restarting: the next check will see the new copy
  };
  setInterval(check, 3000);
  document.addEventListener("visibilitychange", check);
  check();
})();

class ApiError extends Error {}
let inflight = 0;
let statusText = "";

async function api(path, body) {
  inflight++;
  updateStatus();
  try {
    const options = { headers: { "X-UI-Token": token() } };
    if (body !== undefined) {
      options.method = "POST";
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch("/api" + path, options);
    } catch (e) {
      throw new ApiError("The Study Helper is unavailable. If it is restarting after an update, this page will reload in a few seconds. Otherwise, launch the Study Helper again.");
    }
    if (response.status === 403) {
      throw new ApiError("This tab belongs to a previous session. Close it and open the Study Helper again.");
    }
    // The page files are read from disk, the server code only at start: a helper started before
    // an update serves the new page but does not know its new requests yet.
    const outdated = "The running Study Helper needs an update to use this feature. Wait for the page to reload or close all Study Helper tabs and relaunch the app.";
    if (response.status === 404 || response.status === 405) throw new ApiError(outdated);
    let data;
    try { data = await response.json(); } catch (e) { throw new ApiError(outdated); }
    if (data && typeof data === "object" && !Array.isArray(data) && data.error) {
      let message = String(data.error);
      if (!path.startsWith("/tumonline/") && /setup/i.test(message) && !/setup-tumonline/i.test(message)) {
        message += "\n→ Run python -I tum_moodle_auto.py setup in a terminal to save your TUM credentials.";
      }
      throw new ApiError(message);
    }
    return data;
  } finally {
    inflight--;
    updateStatus();
  }
}

// A small spinner in the corner while requests run; it only appears after 300 ms so quick
// local reads (plan, course map) do not flash it. The text is for screen readers and the tooltip.
let busyTimer = null;
function updateStatus() {
  const busy = $("#status");
  const text = statusText || "Loading. The first TUM sign-in may take a few seconds.";
  $("#status-text").textContent = text;
  busy.title = text;
  if (inflight > 0) {
    if (busy.hidden && !busyTimer) busyTimer = setTimeout(() => { busyTimer = null; if (inflight > 0) busy.hidden = false; }, 300);
  } else {
    clearTimeout(busyTimer);
    busyTimer = null;
    busy.hidden = true;
  }
}
function spinner(label) {
  return h("span", { class: "spinner small", role: "img", "aria-label": label, title: label });
}

// ---------------------------------------------------------------- dom helpers

function $(selector, root = document) { return root.querySelector(selector); }

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "href") { const safe = safeUrl(value); if (safe) el.setAttribute("href", safe); }
    else el.setAttribute(key, value === true ? "" : value);
  }
  append(el, children);
  return el;
}
function append(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}
function safeUrl(value) {
  if (typeof value !== "string") return null;
  if (value.startsWith("#")) return value;
  try {
    const url = new URL(value, "https://www.moodle.tum.de");
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch (e) { return null; }
}
function external(url, text) {
  const safe = safeUrl(url);
  return safe ? h("a", { href: safe, target: "_blank", rel: "noopener noreferrer" }, text) : null;
}
function button(text, onclick, cls = "btn") { return h("button", { type: "button", class: cls, onclick }, text); }
function chip(text, kind = "") { return h("span", { class: "chip " + kind }, text); }
function notice(text, kind = "error") { return h("div", { class: "notice " + kind }, text); }
function empty(text) { return h("div", { class: "empty" }, text); }
function show(...children) {
  const main = $("#main");
  main.replaceChildren();
  append(main, children);
}
function pageHead(title, brief = null, moreText = null, right = null) {
  const left = h("div", { class: "page-head-main" },
    h("div", { class: "page-title-line" },
      h("h1", null, title),
      moreText ? h("details", { class: "help-pop" }, h("summary", null, "About this page"), h("p", null, moreText)) : null),
    brief ? h("p", { class: "page-sub" }, brief) : null);
  return h("header", { class: "page-head" }, left, right ? h("div", { class: "page-head-side" }, right) : null);
}

let toastTimer;
function toast(text, error = false) {
  const el = $("#toast");
  el.textContent = text;
  el.className = "toast" + (error ? " error" : "");
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, error ? 8000 : 4000);
}

// Render an async section: placeholder → content, or a readable error.
// keep: a name for this view. The nodes of its last good render stay in memory (this page load
// only) and are shown again at once, unclickable, while the fresh render is read; some views wait
// for Moodle or Artemis for seconds. Plans and the course board keep data instead (viewWithCopy).
const keptViews = new Map();
async function load(container, work, keep = null) {
  const kept = keep ? keptViews.get(keep) : null;
  if (kept) {
    kept.forEach(node => { if (node.nodeType === 1) node.inert = true; });
    container.replaceChildren(...kept);
  } else container.replaceChildren(h("div", { class: "empty" }, "Loading…"));
  try {
    const result = await work();
    const scroll = window.scrollY;
    container.replaceChildren();
    append(container, [result]);
    if (kept) window.scrollTo(0, scroll);
    if (keep && container.isConnected) {
      keptViews.delete(keep);
      keptViews.set(keep, [...container.childNodes]);
      while (keptViews.size > 24) keptViews.delete(keptViews.keys().next().value);
    }
  } catch (e) {
    const message = e.message || String(e);
    if (kept && container.isConnected && kept.every(node => node.parentNode === container)) {
      kept.forEach(node => { if (node.nodeType === 1) node.inert = false; });
      container.prepend(notice("Could not load the latest data. Showing the saved copy. " + message));
    } else container.replaceChildren(notice(message));
  }
}

function confirmDialog(title, body, okText = "Confirm") {
  const dialog = $("#dialog");
  $("#dialog-title").textContent = title;
  const holder = $("#dialog-body");
  holder.replaceChildren();
  append(holder, [body]);
  $("#dialog-ok").textContent = okText;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise(resolve => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
  });
}

// ---------------------------------------------------------------- top bar & theme
// Munich '72 Cobalt & Signal theme: mineral birch light (default) and midnight cobalt dark.

const THEME_KEY = "tum-ui-theme";
function applyTheme(theme) {
  const mode = theme === "dark" ? "dark" : "light";
  document.documentElement.dataset.theme = mode;
  const btn = $("#theme-toggle"), label = $("#theme-toggle-text");
  if (btn) {
    btn.setAttribute("aria-pressed", String(mode === "dark"));
    btn.setAttribute("aria-label", mode === "dark" ? "Switch to light mode" : "Switch to dark mode");
  }
  if (label) label.textContent = mode === "dark" ? "Light" : "Dark";
}
(function initTheme() {
  let theme = "light";
  try { theme = localStorage.getItem(THEME_KEY) || "light"; } catch (e) { /* in-memory fallback */ }
  applyTheme(theme);
  $("#theme-toggle")?.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(next);
    try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* ignore storage errors */ }
  });
})();

function greetingText(hour) {
  return hour < 5 ? "Good evening" : hour < 11 ? "Good morning" : hour < 13 ? "Good afternoon" : hour < 18 ? "Good afternoon" : "Good evening";
}
function updateTopbar() {
  const now = new Date();
  const greet = $("#greet"), date = $("#today-date");
  if (greet) greet.textContent = greetingText(now.getHours());
  if (date) date.textContent = DAY_WITH_DATE.format(now);
}

// ---------------------------------------------------------------- formatting

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const SHORT_DATE = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const DAY_WITH_DATE = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short" });
const MONTH_SHORT = new Intl.DateTimeFormat("en-GB", { month: "short" });
const MONTH_YEAR = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric" });

function countText(count, noun) {
  return `${count} ${noun}${Number(count) === 1 ? "" : "s"}`;
}

function dayLabel(date) {
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const day = new Date(date); day.setHours(0, 0, 0, 0);
  const diff = Math.round((day - today) / 86400000);
  const base = DAY_WITH_DATE.format(date);
  return diff === 0 ? `Today · ${base}` : diff === 1 ? `Tomorrow · ${base}` : base;
}
function timeLabel(date) {
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}
function remaining(date) {
  const hours = (date - new Date()) / 3600000;
  if (hours < 0) return "Overdue";
  if (hours < 1) return `${Math.max(1, Math.round(hours * 60))} min left`;
  if (hours < 48) return `${Math.round(hours)} h left`;
  return `${countText(Math.round(hours / 24), "day")} left`;
}
function dateText(value) {
  if (!value) return "";
  const date = new Date(value);
  if (isNaN(date)) return String(value);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

const TYPES = {
  resource: "File", folder: "Folder", assign: "Assignment", forum: "Forum", page: "Page", url: "Link", quiz: "Quiz",
  label: "Label", lti: "External tool", choice: "Poll", feedback: "Survey", glossary: "Glossary", book: "Book",
  h5pactivity: "H5P", workshop: "Peer assessment", lesson: "Lesson", wiki: "Wiki", scorm: "SCORM", data: "Database",
  bigbluebuttonbn: "Live session", zoom: "Zoom", choicegroup: "Group choice", course: "Course", attendance: "Attendance",
};
function typeName(type) { return TYPES[type] || type || "Other"; }

// ---------------------------------------------------------------- shared data

const cache = { courses: {}, map: null };
async function courseMap(refresh = false) {
  if (!cache.map || refresh) cache.map = await api("/map");
  return cache.map;
}
async function courseList(which) {
  if (!cache.courses[which]) cache.courses[which] = await api("/courses?which=" + which);
  return cache.courses[which];
}
async function findCourse(id) {
  for (const list of Object.values(cache.courses)) {
    const hit = list.find(c => c.id === id);
    if (hit) return hit;
  }
  return (await courseList("all")).find(c => c.id === id) || null;
}
// Course names from the course map (English) instead of Moodle's own, which are partly German.
async function titlesById() {
  try {
    const map = await courseMap();
    return new Map(map.entries.filter(e => e.moodle_id).map(e => [e.moodle_id, e.title]));
  } catch (e) { return new Map(); }
}

async function defaultInbox(courseId, key = "moodle_id") {
  try {
    const map = await courseMap();
    const entry = courseId ? map.entries.find(e => e[key] === courseId) : null;
    return entry ? entry.inbox : map.inbox;
  } catch (e) { return ""; }
}

// ---------------------------------------------------------------- downloads & reader

async function downloadFile(file, courseId, artemis = false) {
  const dest = await defaultInbox(courseId, artemis ? "artemis_id" : "moodle_id");
  const input = h("input", { class: "path-input", value: dest, "aria-label": "Destination folder" });
  const ok = await confirmDialog("Download file",
    [h("p", null, "File ", h("strong", null, file.name || file.filename || "Untitled")),
     h("p", { class: "muted small" }, "The app creates this folder if needed and keeps existing files."), input],
    "Download");
  if (!ok) return;
  try {
    const result = await api("/download", { url: file.url, dest_dir: input.value.trim(), confirm: true });
    const saved = Array.isArray(result) ? result : [result];
    toast(`Saved ${saved.join(", ")}`);
  } catch (e) { toast(e.message, true); }
}

function openReader(title) {
  $("#reader-title").textContent = title || "Read";
  $("#reader").hidden = false;
  return $("#reader-body");
}
$("#reader-close")?.addEventListener("click", () => { $("#reader").hidden = true; });
document.addEventListener("keydown", e => { if (e.key === "Escape") $("#reader").hidden = true; });

function readPage(url, title, courseId) {
  const body = openReader(title);
  load(body, async () => {
    const page = await api("/page", { url });
    $("#reader-title").textContent = page.title || title || "Read";
    const parts = [h("p", null, external(url, "Open in Moodle ↗")), renderMarkdown(page.text || "")];
    const links = (page.links || []).filter(l => safeUrl(l.url));
    if (links.length) {
      parts.push(h("div", { class: "links" }, h("h3", null, "Files and activities on this page"),
        links.map(link => h("div", { class: "file" },
          h("span", { class: "fname" }, link.text || link.url),
          link.url.includes("pluginfile.php")
            ? button("Download", () => downloadFile({ name: link.text, url: link.url }, courseId), "btn tiny")
            : button("Read", () => readPage(link.url, link.text, courseId), "btn tiny"),
          external(link.url, "↗")))));
    }
    return parts;
  });
}

// Minimal Markdown for read_page output: headings, lists, tables, paragraphs.
function renderMarkdown(text) {
  const root = h("div", { class: "md" });
  const lines = text.split(/\r?\n/);
  let paragraph = [];
  let list = null;
  const flush = () => {
    if (paragraph.length) root.append(h("p", null, paragraph.join(" ")));
    paragraph = [];
  };
  const splitRow = line => line.trim().replace(/^\|/, "").replace(/\|$/, "")
    .split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, "|"));
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) { flush(); list = null; continue; }
    if (line.trim().startsWith("|")) {
      flush(); list = null;
      const rows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) rows.push(splitRow(lines[i++]));
      i--;
      const body = rows.filter((row, index) => !(index === 1 && row.every(c => /^:?-{3,}:?$/.test(c))));
      const [head, ...rest] = body;
      root.append(h("div", { class: "table-wrap" }, h("table", null,
        h("thead", null, h("tr", null, head.map(c => h("th", null, c)))),
        h("tbody", null, rest.map(row => h("tr", null, row.map(c => h("td", null, c))))))));
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      flush(); list = null;
      root.append(h("h" + Math.min(6, heading[1].length + 1), null, heading[2]));
      continue;
    }
    const item = line.match(/^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$/);
    if (item) {
      flush();
      if (!list) { list = h("ul"); root.append(list); }
      const inner = item[2].match(/^#{1,6}\s+(.*)$/);
      const li = h("li", null, inner ? h("strong", null, inner[1]) : item[2]);
      li.style.marginLeft = (Math.floor(item[1].length / 2) * 1.2) + "rem";
      list.append(li);
      continue;
    }
    list = null;
    paragraph.push(line.trim());
  }
  flush();
  return root;
}

// ---------------------------------------------------------------- page: study plan
// Plans come from the planner folder (written by the nightly task); ticks go back there.

const STATE_LABELS = [["done", "Done"], ["half", "Partial"], ["no", "Not done"]];
const INVENTORY_LABELS = [["done", "Done"], ["half", "Needs work"], ["no", "Not done"]];
const COURSE_CLASSES = [["INHN0001", "c-iti"], ["INHN0002", "c-iti"], ["INHN0004", "c-ds"], ["INHN0011", "c-db"],
  ["INHN0014", "c-an"], ["INHN0003", "c-ca"], ["MGTHN0133", "c-en"], ["CITHN2014", "c-ai"], ["research", "c-rs"], ["extracurricular", "c-ex"]];
function courseClass(key) {
  const hit = COURSE_CLASSES.find(([prefix]) => String(key || "").startsWith(prefix));
  return hit ? hit[1] : "";
}
function isoDate(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}
function localDay(text) { return new Date(text + "T12:00:00"); }
function daysBetween(from, to) {
  const utc = text => { const [y, m, d] = text.split("-").map(Number); return Date.UTC(y, m - 1, d); };
  return Math.round((utc(to) - utc(from)) / 86400000);
}
function berlinDate(value = new Date()) {
  const parts = new Intl.DateTimeFormat("en", { timeZone: "Europe/Berlin", year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(value);
  const part = name => parts.find(p => p.type === name).value;
  return `${part("year")}-${part("month")}-${part("day")}`;
}
function berlinStamp(value) {
  const d = new Date(value);
  return isNaN(d) ? "Time unavailable" : new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Berlin", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
  }).format(d);
}
function shortDate(text) { return SHORT_DATE.format(localDay(text)); }
function planDayLabel(text, today) {
  const base = DAY_WITH_DATE.format(localDay(text));
  const diff = daysBetween(today, text);
  return diff === 0 ? `Today · ${base}` : diff === 1 ? `Tomorrow · ${base}` : diff === -1 ? `Yesterday · ${base}` : base;
}
function hoursText(minutes) { return String(Math.round(minutes / 6) / 10); }
function minutesText(minutes) {
  const m = Number(minutes) || 0;
  return m >= 120 && m % 30 === 0 ? `${m / 60} h` : `${m} min`;
}
const STATE_SHARE = { done: 1, half: 0.5 };
const FINISHED_STATES = ["done", "dropped"];
function courseAnchor(key) { return "course-" + String(key).replace(/[^\w-]/g, "_"); }
function jumpToCourse(key, name) {
  const target = document.getElementById(courseAnchor(key));
  if (!target) { toast(`No tasks for ${name || "this course"} on the selected date.`); return; }
  target.scrollIntoView({ behavior: "smooth", block: "start" });
  target.classList.remove("flash");
  void target.offsetWidth;  // restart the highlight when the same course is clicked again
  target.classList.add("flash");
}

// Pages seen before in this tab (plans, the course board) are shown at once from the last
// response, then replaced by the fresh one (reading them takes the helper a few hundred
// milliseconds). Copies live only in this tab (sessionStorage, like the token), the newest
// COPY_LIMIT pages.
const COPY_LIMIT = 8;
const copyMemory = new Map();  // JSON text, so a render can never change a kept copy
const copyLoadSeq = new Map();
function copyRead(key) {
  let text = copyMemory.get(key) || null;
  if (!text) try { text = sessionStorage.getItem(key); } catch (e) { /* in-memory only */ }
  try { return text ? JSON.parse(text) : null; } catch (e) { return null; }
}
function copyWrite(key, data) {
  const text = JSON.stringify(data);
  copyMemory.delete(key);
  copyMemory.set(key, text);
  while (copyMemory.size > COPY_LIMIT) copyMemory.delete(copyMemory.keys().next().value);
  try {
    const order = JSON.parse(sessionStorage.getItem("page-copy-order") || "[]").filter(k => k !== key);
    order.push(key);
    while (order.length > COPY_LIMIT) sessionStorage.removeItem(order.shift());
    sessionStorage.setItem("page-copy-order", JSON.stringify(order));
    sessionStorage.setItem(key, text);
  } catch (e) {
    try { sessionStorage.removeItem(key); } catch (e2) { /* full or unavailable: memory still works */ }
  }
}
// newest: no later request for the same page has started, so this answer may be shown and kept.
async function fetchCopy(key, path) {
  const seq = (copyLoadSeq.get(key) || 0) + 1;
  copyLoadSeq.set(key, seq);
  const data = await api(path);
  const newest = copyLoadSeq.get(key) === seq;
  if (newest) copyWrite(key, data);
  return { data, newest };
}
// Draws render(copy) at once when there is one, then render(fresh data) in its place.
function viewWithCopy(key, path, render, label) {
  const holder = h("div");
  show(holder);
  const route = location.hash;
  let stale = false;
  const cached = copyRead(key);
  if (cached) {
    try { append(holder, [render(cached)]); stale = true; }
    catch (e) { holder.replaceChildren(); }  // a copy the current page code cannot read: wait instead
  }
  // Clicks on the old copy could act on ticks that changed since; they wait for the fresh one.
  if (stale) holder.inert = true;
  else holder.replaceChildren(h("div", { class: "empty" }, "Loading…"));
  statusText = `Loading ${label}…`;
  (async () => {
    try {
      const { data, newest } = await fetchCopy(key, path);
      if (!newest || location.hash !== route || !holder.isConnected) return;
      const scroll = window.scrollY;
      const page = render(data);
      holder.replaceChildren();
      append(holder, [page]);
      holder.inert = false;
      if (stale) window.scrollTo(0, scroll);
    } catch (e) {
      if (location.hash !== route || !holder.isConnected) return;
      holder.inert = false;
      const message = e.message || String(e);
      if (stale) holder.prepend(notice(`Could not load the latest ${label}. Showing the saved copy. ` + message));
      else holder.replaceChildren(notice(message));
    } finally { statusText = ""; }
  })();
}

function planCacheKey(date) { return "plan-cache:" + (date || "today"); }
function planPath(date) { return "/plan" + (date ? "?date=" + encodeURIComponent(date) : ""); }
function viewPlan(date) {
  viewWithCopy(planCacheKey(date), planPath(date), data => planPage(data, !date), "study plan");
}

let planToday = berlinDate();
const planOpenMemory = new Map();
function planDisclosure(key, title, ...children) {
  const storageKey = "plan-open:" + key;
  let open = planOpenMemory.get(storageKey) || false;
  try { const stored = sessionStorage.getItem(storageKey); if (stored !== null) open = stored === "1"; } catch (e) { /* in-memory fallback */ }
  const details = h("details", { class: "plan-disclosure", open: open || null }, h("summary", null, title), children);
  details.addEventListener("toggle", () => {
    planOpenMemory.set(storageKey, details.open);
    try { sessionStorage.setItem(storageKey, details.open ? "1" : "0"); } catch (e) { /* in-memory fallback */ }
  });
  return details;
}
function taskAnchor(day, id) { return `task-${day}-${id}`; }
function planVisible(element) {
  if (!element || !element.getClientRects().length) return false;
  for (let parent = element.parentElement; parent; parent = parent.parentElement) {
    if (parent.tagName === "DETAILS" && !parent.open) return false;
  }
  return true;
}
function jumpToTask(day, id) {
  const target = document.getElementById(taskAnchor(day, id));
  if (!target) return;
  for (let parent = target.parentElement; parent; parent = parent.parentElement) if (parent.tagName === "DETAILS") parent.open = true;
  target.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth", block: "center" });
  target.focus({ preventScroll: true });
}
function planWeek(entries, shown, today) {
  const byDate = new Map(entries.filter(e => !e.inventory).map(e => [e.date, e]));
  const start = localDay(shown);
  start.setDate(start.getDate() - (start.getDay() + 6) % 7);
  return h("nav", { class: "plan-week", "aria-label": "Plan dates this week" }, Array.from({ length: 7 }, (_, i) => {
    const date = new Date(start); date.setDate(date.getDate() + i);
    const iso = isoDate(date), entry = byDate.get(iso);
    const cls = "week-day" + (iso === shown ? " selected" : "") + (iso === today ? " today" : "");
    const children = [h("span", null, WEEKDAYS[date.getDay()]), h("b", null, String(date.getDate())),
      h("small", null, entry ? [`${entry.planned_done ?? entry.done}/${entry.planned_tasks ?? entry.tasks}`, h("span", { class: "week-count-label" }, " tasks")] : iso === today ? "No plan yet" : "No tasks")];
    return entry || iso === today ? h("a", { class: cls, href: iso === today ? "#/history" : "#/plan/" + iso,
      "aria-current": iso === shown ? "date" : null, "aria-label": planDayLabel(iso, today) }, children) : h("span", { class: cls + " unavailable" }, children);
  }));
}

function generationBlock(data) {
  const g = data.generation;
  if (!g) return notice("Restart the Study Helper to see the latest plan status.", "info");
  const stateNames = { published: "Published", running: "Generating", stale: "No recent updates", failed: "Generation failed", missing: "No published plan" };
  const stageNames = { practice: "Daily Java exercise", publish: "Plan publication", calendar: "Timetable and calendar", materials: "Material review", feedback: "Study feedback" };
  const lastStage = stageNames[g.last_stage] || (/^sync-moodle/.test(g.last_stage) ? "Moodle file sync" : /^sync-artemis/.test(g.last_stage) ? "Artemis file sync" : "Data and plan preparation");
  const details = [h("p", null, `Target date ${g.target_date} · ${stateNames[g.state] || "Status unknown"}`),
    g.last_activity_at ? h("p", null, "Last updated ", berlinStamp(g.last_activity_at), " Berlin time") : null,
    g.last_stage ? h("p", null, "Last completed stage ", lastStage, g.last_stage_at ? " · " + berlinStamp(g.last_stage_at) : "") : null,
    g.draft_available && g.state !== "published" ? h("p", null, "A draft is ready for publication.") : null,
    g.message ? h("p", null, g.message) : null];
  const material = data.materials_status;
  if (material) details.push(h("p", null, material.error || `${material.pending || 0} items to review or schedule · ${material.unavailable || 0} to recheck`));
  for (const source of ((data.plan || {}).sources || []).filter(s => s && s.ok === false)) {
    details.push(h("p", { class: "generation-error" }, `Could not read ${source.name || "a source"}. ${source.note || "This part may be incomplete."}`));
  }
  return h("div", { class: "generation " + g.state },
    h("span", { class: "generation-label" }, `${shortDate(g.target_date)} plan · ${stateNames[g.state] || "Status unknown"}`),
    planDisclosure(`${data.date || data.today}/generation`, "Generation details", details));
}

function planPriority(tasks, preferred = [], finished = () => false) {
  const order = new Map(preferred.map((id, i) => [id, i]));
  const rank = task => task.kind === "deadline" ? 0 : task.kind === "test_prep" ? 1 : 2;
  return tasks.filter(t => t.section !== "research" && !finished(t))
    .map((task, i) => ({ task, i })).sort((a, b) =>
      (order.get(a.task.id) ?? 3) - (order.get(b.task.id) ?? 3) || rank(a.task) - rank(b.task) || a.i - b.i)
    .slice(0, 3).map(({ task }) => task);
}

function upcomingTiming(item, today) {
  const days = item.date ? daysBetween(today, item.date) : NaN;
  return Number.isFinite(days) ? { days, label: shortDate(item.date) + (item.time ? " " + item.time : "") }
    : { days: null, label: item.date_text || "Date to be confirmed" };
}

function planPage(data, automatic) {
  const plan = data.plan, today = data.today, day = data.date;
  planToday = today;
  const derived = data.derived || {};
  const currentPlan = { ...plan, ...derived, learning_feedback: data.learning_feedback, moodle_calendar: data.moodle_calendar };
  const refreshPage = async (options = {}) => {
    const route = location.hash, scroll = window.scrollY;
    const anchor = options.anchor && document.getElementById(options.anchor);
    const group = anchor && anchor.closest(".course-group");
    const before = anchor && anchor.getBoundingClientRect().top;
    const groupBefore = group && group.getBoundingClientRect().top;
    const fallback = anchor && [...document.querySelectorAll('.task')].find(el => el !== anchor && planVisible(el) && el.getBoundingClientRect().top > before);
    const fallbackBefore = fallback && fallback.getBoundingClientRect().top;
    const { data: latest, newest } = await fetchCopy(planCacheKey(automatic ? null : day), planPath(day));
    if (location.hash !== route || !newest) return;  // a later refresh draws the page
    show(...planPage(latest, automatic));
    await new Promise(resolve => requestAnimationFrame(() => {
      const next = options.anchor && document.getElementById(options.anchor);
      const nextGroup = group && document.getElementById(group.id);
      const nextFallback = fallback && document.getElementById(fallback.id);
      if (planVisible(next)) window.scrollBy(0, next.getBoundingClientRect().top - before);
      else if (planVisible(nextFallback)) window.scrollBy(0, nextFallback.getBoundingClientRect().top - fallbackBefore);
      else if (nextGroup) window.scrollBy(0, nextGroup.getBoundingClientRect().top - groupBefore);
      else window.scrollTo(0, scroll);
      resolve();
    }));
  };
  const calendar = data.calendar || [];
  const inventoryDates = new Set(calendar.filter(e => e.inventory).map(e => e.date));
  const isInventory = inventoryDates.has(day);
  const daily = data.dates.filter(d => !inventoryDates.has(d));
  const index = day ? daily.indexOf(day) : -1;
  const prev = index > 0 ? daily[index - 1] : null;
  const next = index >= 0 && index < daily.length - 1 ? daily[index + 1] : null;
  const nav = h("div", { class: "day-nav" },
    prev ? button("‹ " + shortDate(prev), () => { location.hash = "#/plan/" + prev; }, "btn tiny") : null,
    !automatic ? button("Back to today", () => { location.hash = "#/history"; }, "btn tiny") : null,
    button("Refresh plan", () => refreshPage(), "btn tiny"),
    next ? button(shortDate(next) + " ›", () => { location.hash = "#/plan/" + next; }, "btn tiny") : null);
  const parts = [];
  if (data.generation && data.generation.today_missing && day && day < today) {
    parts.push(notice(`No published plan for ${shortDate(today)}. Showing the plan from ${shortDate(day)}.`, "info"));
  }
  parts.push(h("div", { class: "plan-top" },
    h("div", { class: "plan-date" }, "Viewing ", isInventory ? "Semester checklist" : planDayLabel(day || today, today)), nav),
    h("h1", null, (plan && plan.title) || (day === today ? "Today's plan" : day ? shortDate(day) + " plan" : "Today's plan")),
    generationBlock(data), planWeek(calendar, day || today, today),
    planDisclosure(`${day || today}/calendar`, "Monthly calendar", planCalendar(calendar, day || today, today)));
  if (!plan) {
    parts.push(notice(data.error || "The plan for this date will appear here once it is published.", "info"));
    return parts;
  }
  if (plan.generated_at) parts.push(h("p", { class: "plan-stamp muted small" }, "Generated ", berlinStamp(plan.generated_at), " Berlin time"));
  if (plan.revision && plan.revision.at) parts.push(h("p", { class: "plan-stamp muted small" },
    "Reviewed ", berlinStamp(plan.revision.at), " Berlin time · ", plan.revision.reason));
  if (day < today) parts.push(h("p", { class: "historical-note" }, `Archived plan for ${shortDate(day)}. Relative dates in the notes refer to that day.`));
  const renderNotice = (item, index) => {
    const text = typeof item === "string" ? item : item && item.text;
    return text ? h("li", { class: "plan-notice" },
      h("span", { class: "notice-num", "aria-hidden": "true" }, String(index + 1)),
      h("span", { class: "notice-text" }, text, item.url ? [" ", external(item.url, "View ↗")] : null)) : null;
  };
  const notices = (plan.notices || []).filter(item => typeof item === "string" || item && item.text);
  if (notices.length) parts.push(h("section", { class: "plan-alerts", "aria-label": day < today ? "Notices for this date" : "Important notices" },
    h("div", { class: "plan-alerts-head" }, h("h2", null, day < today ? "Notices for this date" : "Notices"), h("span", { class: "muted small" }, countText(notices.length, "notice"))),
    h("ol", { class: "notice-ledger" }, notices.map(renderNotice))));
  const states = { [day]: { ...data.states } };
  const tasks = plan.tasks.map(t => ({ ...t, remaining: (derived.task_remaining || {})[day + "/" + t.id] }));
  if (isInventory || plan.kind === "inventory") return parts.concat(inventoryBody(plan, day, states[day], refreshPage));
  const fresh = tasks.filter(t => !t.auto_carry);
  const carried = tasks.filter(t => t.auto_carry);
  const finished = t => FINISHED_STATES.includes(states[day][t.id]) || t.remaining && t.remaining.resolved;
  const leftMinutes = t => t.remaining ? Number(t.remaining.minutes_left) || 0
    : finished(t) ? 0 : (Number(t.minutes) || 0) * (1 - (STATE_SHARE[states[day][t.id]] || 0));
  // An already-running helper serves new assets before its Python code is restarted.
  // Keep its existing task totals readable while generationBlock explains the restart.
  const sumMinutes = items => items.reduce((sum, t) => sum + (Number(t.minutes) || 0), 0);
  const summary = data.summary || {
    planned_minutes: sumMinutes(fresh), course_minutes: sumMinutes(fresh.filter(t => t.section !== 'research')),
    research_minutes: sumMinutes(fresh.filter(t => t.section === 'research')),
    completed_minutes: fresh.reduce((sum, t) => sum + (Number(t.minutes) || 0) * (STATE_SHARE[states[day][t.id]] || 0), 0),
    debt_hours: derived.debt && derived.debt.total_hours, recorded_focus_seconds: null,
  };
  const stat = (label, value, unit, detail, cls = "") => h("div", { class: "stat " + cls }, h("div", { class: "k" }, label),
    h("div", { class: "v" }, value, h("small", null, unit)), detail ? h("p", { class: "stat-detail" }, detail) : null);
  const progress = h("i");
  progress.style.width = Math.min(100, summary.planned_minutes ? summary.completed_minutes / summary.planned_minutes * 100 : 0) + "%";
  parts.push(h("section", { class: "stats", "aria-label": "Plan overview" },
    stat("Time planned", hoursText(summary.planned_minutes || 0), "h",
      `Coursework ${hoursText(summary.course_minutes || 0)} h · Research and other ${hoursText(summary.research_minutes || 0)} h`),
    h("div", { class: "stat" }, h("div", { class: "k" }, "Completed work"), h("div", { class: "v" }, hoursText(summary.completed_minutes || 0),
      h("small", null, `/ ${hoursText(summary.planned_minutes || 0)} h`)), h("div", { class: "bar" }, progress),
      h("p", { class: "stat-detail" }, `Estimated from check marks · ${minutesText(summary.carried_completed_minutes || 0)} of carried-over work completed`)),
    stat("Carryover", String(summary.debt_hours ?? "—"), "h", `Unfinished work before ${shortDate(day)}, counted once per original task`, "debt"),
    stat("Focus time logged", summary.recorded_focus_seconds === null || summary.recorded_focus_seconds === undefined ? "—" : durText(summary.recorded_focus_seconds),
      "", summary.focus_error || `Actual time on ${shortDate(day)}`)));
  const priority = planPriority(fresh, plan.priority_tasks || [], finished);
  if (day === today && priority.length) {
    parts.push(h("section", { class: "next-tasks", "aria-label": "Priority tasks" }, h("div", { class: "section-h" }, h("h2", null, "Priority tasks"),
      h("span", null, "From this plan")),
      h("div", { class: "list next-list" }, priority.map(task => h("div", { class: "next-task " + courseClass(task.course_key) },
        h("div", null, h("span", { class: "course" }, task.course), button(task.title, () => jumpToTask(day, task.id), "task-jump")),
        h("span", { class: "muted small" }, minutesText(leftMinutes(task))), button("Focus on this task", () => focusOnTask(task, day), "btn tiny"))))));
  }
  const main = h("div");
  const row = (task, rowDay = day, rowStates = states[day], feedback = data.feedback) => taskRow(task, rowDay, rowStates, refreshPage, STATE_LABELS, feedback && feedback[task.id]);
  main.append(h("div", { class: "section-h" }, h("h2", null, "Coursework"), h("span", null, "Today's tasks first · Expand carryover when needed")));
  const groups = new Map();
  for (const task of [...fresh.filter(t => t.section !== "research"), ...carried]) {
    const key = task.course_key || task.course || "other";
    if (!groups.has(key)) groups.set(key, { key, course: (task.course || "Other").split(" · ")[0], fresh: [], carried: [] });
    groups.get(key)[task.auto_carry ? "carried" : "fresh"].push(task);
  }
  if (!groups.size) main.append(empty("No coursework planned for this date."));
  for (const g of groups.values()) {
    const activeFresh = g.fresh.filter(t => !finished(t)), activeCarried = g.carried.filter(t => !finished(t));
    const closed = [...g.fresh, ...g.carried].filter(finished);
    main.append(h("section", { class: "course-group " + courseClass(g.key), id: courseAnchor(g.key) },
      h("div", { class: "group-h" }, h("i"), h("b", null, g.course),
        h("span", null, `${countText(activeFresh.length, "task")} to do · ${hoursText(activeFresh.reduce((sum, t) => sum + leftMinutes(t), 0))} h estimated`)),
      activeFresh.length ? h("div", { class: "list" }, activeFresh.map(t => row(t))) : h("p", { class: "muted small" }, "No new tasks left for this course."),
      activeCarried.length ? planDisclosure(`${day}/${g.key}/carry`,
        `Carryover · ${countText(activeCarried.length, "task")} · ${hoursText(activeCarried.reduce((sum, t) => sum + leftMinutes(t), 0))} h estimated`,
        h("div", { class: "list" }, activeCarried.map(t => row(t)))) : null,
      closed.length ? planDisclosure(`${day}/${g.key}/closed`, `Completed or skipped · ${countText(closed.length, "task")}`,
        h("div", { class: "list" }, closed.map(t => row(t)))) : null));
  }
  const courseTotal = (summary.course_minutes || 0) + carried.filter(t => !finished(t)).reduce((sum, t) => sum + leftMinutes(t), 0);
  if (summary.target_max_minutes && courseTotal > summary.target_max_minutes) {
    main.append(h("p", { class: "muted small workload-note" },
      `About ${hoursText(courseTotal)} h left including carryover. Today's coursework target is ${plan.targets.course_hours} h.`));
  }
  const research = fresh.filter(t => t.section === "research"), week = currentPlan.research_week;
  if (research.length || week) {
    append(main, [h("div", { class: "section-h" }, h("h2", null, "Research and other work"),
      week ? h("span", null, `This week ${week.done_hours ?? 0} / ${week.target_hours ?? "?"} h`) : null),
      research.filter(t => !finished(t)).length ? h("div", { class: "list" }, research.filter(t => !finished(t)).map(t => row(t))) : null,
      research.filter(finished).length ? planDisclosure(`${day}/research/closed`, "Completed research and other work",
        h("div", { class: "list" }, research.filter(finished).map(t => row(t)))) : null]);
  }
  const previous = data.previous;
  if (previous && previous.tasks.length) {
    states[previous.date] = { ...previous.states };
    main.append(planDisclosure(`${day}/previous`, previous.inventory ? "Update semester checklist" : `Update ${countText(previous.tasks.length, "task")} from ${shortDate(previous.date)}`,
      previous.inventory ? h("a", { href: "#/plan/" + previous.date }, "Open checklist") : h("div", { class: "list" },
        previous.tasks.map(t => row({ ...t, remaining: (derived.task_remaining || {})[previous.date + "/" + t.id] }, previous.date, states[previous.date], previous.feedback)))));
  }
  parts.push(h("div", { class: "plan-grid" }, main, planAside(currentPlan, today)));
  return parts;
}

// Month board above the plan: a day with a plan opens it, and a thin bar shows how much of
// it is ticked. The inventory is a tile of its own beside the month, not listed under its date.
const CAL_WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
function planCalendar(entries, shown, today) {
  if (!entries.length) return null;
  const share = e => e.tasks ? Math.min(1, (e.done + e.half / 2) / e.tasks) : 0;
  const bar = e => { const i = h("i"); i.style.width = Math.round(share(e) * 100) + "%"; return h("span", { class: "cal-bar" }, i); };
  const byDate = new Map(entries.filter(e => !e.inventory).map(e => [e.date, e]));
  const months = [...byDate.keys(), today].map(d => d.slice(0, 7)).sort();
  let month = (byDate.has(shown) ? shown : byDate.has(today) || !byDate.size ? today : [...byDate.keys()].pop()).slice(0, 7);
  const grid = h("div", { class: "cal-grid" });
  const title = h("b");
  const back = button("‹", () => { month = shiftMonth(month, -1); render(); }, "btn tiny");
  const ahead = button("›", () => { month = shiftMonth(month, 1); render(); }, "btn tiny");
  back.setAttribute("aria-label", "Previous month");
  ahead.setAttribute("aria-label", "Next month");

  function render() {
    const [y, m] = month.split("-").map(Number);
    title.textContent = MONTH_YEAR.format(new Date(y, m - 1, 1));
    back.disabled = month <= months[0];
    ahead.disabled = month >= months[months.length - 1];
    const lead = (new Date(y, m - 1, 1).getDay() + 6) % 7;  // weeks start on Monday
    const cells = CAL_WEEKDAYS.map(d => h("span", { class: "cal-wd" }, d));
    for (let i = 0; i < lead; i++) cells.push(h("span", { class: "cal-day blank" }));
    for (let d = 1; d <= new Date(y, m, 0).getDate(); d++) {
      const iso = `${month}-${pad2(d)}`;
      const entry = byDate.get(iso);
      const cls = "cal-day" + (iso === today ? " today" : "") + (entry && iso === shown ? " sel" : "");
      if (!entry) { cells.push(h("span", { class: cls }, h("span", { class: "num" }, String(d)))); continue; }
      cells.push(h("a", { class: cls + " has", href: iso === today ? "#/history" : "#/plan/" + iso,
        title: `${planDayLabel(iso, today)} · ${entry.done} of ${entry.tasks} done` + (entry.half ? `, ${entry.half} partly done` : ""),
        "aria-current": iso === shown ? "date" : null },
        h("span", { class: "num" }, String(d)), bar(entry)));
    }
    grid.replaceChildren(...cells);
  }
  render();

  const inventories = entries.filter(e => e.inventory).map(e => h("a", {
    class: "cal-inv" + (e.date === shown ? " sel" : ""), href: "#/plan/" + e.date, "aria-current": e.date === shown ? "page" : null },
    h("span", { class: "k" }, "Semester checklist"),
    h("b", null, String(e.done), h("small", null, `/ ${e.tasks} done`)),
    e.half ? h("span", { class: "k" }, `${e.half} need work`) : null, bar(e)));
  return h("section", { class: "cal" + (inventories.length ? "" : " solo"), "aria-label": "Plan calendar" },
    inventories.length ? h("div", { class: "cal-side" }, inventories) : null,
    h("div", { class: "cal-month" }, h("div", { class: "cal-head" }, title, h("span", { class: "cal-nav" }, back, ahead)), grid));
}
function shiftMonth(month, step) {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(y, m - 1 + step, 1);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}`;
}

function inventoryBody(plan, day, dayStates, refreshPage) {
  const stats = h("section", { class: "stats" });
  const tasks = plan.tasks;
  const renderStats = () => {
    const marked = tasks.filter(t => dayStates[t.id]).length;
    const done = tasks.filter(t => dayStates[t.id] === "done").length;
    const left = tasks.filter(t => t.required !== false)
      .reduce((sum, t) => sum + (Number(t.minutes) || 0) * (1 - (STATE_SHARE[dayStates[t.id]] || 0)), 0);
    stats.replaceChildren(
      h("div", { class: "stat" }, h("div", { class: "k" }, "Checklist items"), h("div", { class: "v" }, String(tasks.length), h("small", null, "items"))),
      h("div", { class: "stat" }, h("div", { class: "k" }, "Reviewed"), h("div", { class: "v" }, String(marked), h("small", null, `/ ${tasks.length}`))),
      h("div", { class: "stat" }, h("div", { class: "k" }, "Completed"), h("div", { class: "v" }, String(done), h("small", null, "items"))),
      h("div", { class: "stat debt" + (left === 0 ? " clear" : "") }, h("div", { class: "k" }, "Remaining required work"),
        h("div", { class: "v" }, hoursText(left), h("small", null, "h"))));
  };
  renderStats();
  const groups = new Map();
  for (const task of tasks) {
    const key = task.course || "Other";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(task);
  }
  const lists = [...groups].map(([course, items]) => [
    h("div", { class: "section-h" }, h("h2", null, course), h("span", null, countText(items.length, "item"))),
    h("div", { class: "list" }, items.map(t => taskRow(t, day, dayStates, refreshPage || renderStats, INVENTORY_LABELS)))]);
  return [stats, h("div", { class: "inventory" }, lists)];
}

function taskRow(task, day, dayStates, refresh, labels = STATE_LABELS, feedback = {}) {
  const row = h("div", { class: "task " + courseClass(task.course_key), id: taskAnchor(day, task.id), tabindex: "-1" });
  row.dataset.state = dayStates[task.id] || "";
  const historical = day < planToday || task.debt_from && task.debt_from < planToday;
  const tags = (task.tags || []).map(tag => {
    const text = typeof tag === "string" ? tag : tag && tag.text;
    if (!text || task.due_at && /今天|明天|截止|天后|\b(?:today|tomorrow|due|in \d+ days?)\b/i.test(text)) return null;
    return h("span", { class: "tag" + (!historical && tag.hot ? " hot" : "") },
      historical && /今天|明天|昨天|天后|\b(?:today|tomorrow|yesterday|in \d+ days?)\b/i.test(text) ? "Original note · " + text : text);
  });
  if (task.due_at) {
    const due = new Date(task.due_at);
    if (!isNaN(due)) {
      const days = daysBetween(planToday, berlinDate(due)), expired = due.getTime() < Date.now();
      tags.push(h("span", { class: "tag" + (expired || days === 0 ? " hot" : "") },
        expired ? "Overdue · " + berlinStamp(due) : days === 0 ? "Due today · " + berlinStamp(due) : days === 1 ? "Due tomorrow · " + berlinStamp(due) : berlinStamp(due) + " due"));
    }
  }
  const links = (task.links || []).map(link => link && external(link.url, (link.text || "Link") + " ↗")).filter(Boolean);
  const buttons = labels.map(([value, label]) => h("button", { type: "button", "data-v": value,
    onclick: () => save(row.dataset.state === value ? null : value) }, label));
  const drop = task.origin === "debt" ? h("button", { type: "button", class: "drop", onclick: async () => {
    if (row.dataset.state === "dropped") return save(null);
    const ok = await confirmDialog("Skip the remaining work?",
      [h("p", null, "This skips the remaining work for the original task across all dates. Its record stays in your plan history."),
       h("p", { class: "muted small" }, "Use Restore to put it back in the plan.")], "Skip remaining");
    if (ok) save("dropped");
  } }) : null;
  const paint = () => {
    if (drop) drop.textContent = row.dataset.state === "dropped" ? "Restore" : "Skip remaining";
    buttons.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.v === row.dataset.state)));
  };

  async function save(state) {
    buttons.forEach(b => { b.disabled = true; });
    try {
      const result = await api("/progress", { date: day, task: task.id, state });
      for (const key of Object.keys(dayStates)) delete dayStates[key];
      Object.assign(dayStates, result.states);
      row.dataset.state = dayStates[task.id] || "";
      paint();
      await refresh({ anchor: row.id });
    } catch (e) { toast(e.message, true); }
    finally { buttons.forEach(b => { b.disabled = false; }); }
  }

  append(row, [
    h("div", { class: "stripe" }),
    h("div", null,
      h("div", { class: "course" }, task.course || "",
        task.origin === "debt" ? h("span", { class: "tag hot" },
          (task.origin_note === "顺延" ? "Carryover" : task.origin_note || "Carryover") +
          (task.debt_from ? " · " + shortDate(task.debt_from) : "")) : null,
        task.required === false && task.section !== "research" ? h("span", { class: "tag" }, "Optional") : null, tags),
      h("div", { class: "title" }, task.title),
      task.resource_note ? h("div", { class: "muted small" }, task.resource_note) : null,
      task.remaining && task.remaining.resolved && !["done", "dropped"].includes(dayStates[task.id])
        ? h("div", { class: "muted small" }, task.remaining.dropped ? "The remaining work was skipped." : "This work was completed on another date.") : null,
      task.remaining && !task.remaining.resolved && task.origin === "debt"
        ? h("div", { class: "muted small" }, "About ", minutesText(task.remaining.minutes_left)) : null,
      historical && task.detail ? h("div", { class: "record-label" }, "Original note · ", shortDate(task.debt_from || day)) : null,
      task.detail ? h("div", { class: "detail" }, task.detail) : null,
      links.length ? h("div", { class: "task-links" }, links) : null,
      (task.materials || []).length ? h("div", { class: "muted small material-refs" }, task.materials.map(m => {
        const path = String(m.path || ""), folder = path.replace(/[\\/][^\\/]+$/, "");
        return h("div", { class: "material-ref" }, h("span", null, "Material ", path.split(/[\\/]/).pop(),
          Array.isArray(m.pages) ? `· pp. ${m.pages[0]}–${m.pages[1]}` : "", m.unavailable ? " · File missing" : ""),
          folder && folder !== path && !m.unavailable ? button("Show in folder", () => openFolder(folder), "btn tiny") : null);
      })) : null,
      task.practice ? practiceBox(task.practice) : null,
      labels === STATE_LABELS ? feedbackBox(task, day, dayStates, feedback || {}, refresh) : null),
    h("div", { class: "side" }, task.minutes ? h("span", { class: "dur" }, minutesText(task.minutes)) : null,
      task.focus_seconds ? h("span", { class: "dur spent", title: "Focus time logged for this task" }, "Focus time " + durText(task.focus_seconds)) : null,
      h("div", { class: "state" }, buttons), drop,
      labels === STATE_LABELS ? button("Focus on this task", () => focusOnTask(task, day), "btn tiny focus-go") : null),
  ]);
  paint();
  return row;
}

function feedbackBox(task, day, dayStates, feedback, refresh) {
  const minutes = h("input", { type: "number", min: "1", max: "1440", step: "1", "aria-label": "Actual time (min)" });
  minutes.value = feedback.actual_minutes ?? "";
  const understanding = h("select", { "aria-label": "Understanding" },
    [["", "Choose later"], ["understood", "Understood"], ["hard", "Difficult"], ["not_understood", "Not understood"]].map(([value, text]) => h("option", { value }, text)));
  understanding.value = feedback.understanding || "";
  const saved = h("span", { class: "muted small", role: "status" });
  const save = button("Save feedback", async () => {
    const value = minutes.value.trim();
    if (value && (!Number.isInteger(Number(value)) || Number(value) < 1 || Number(value) > 1440)) {
      saved.textContent = "Enter a whole number from 1 to 1440 minutes."; return;
    }
    save.disabled = true;
    try {
      await api("/progress", { date: day, task: task.id, state: dayStates[task.id] || null,
        actual_minutes: value ? Number(value) : null, understanding: understanding.value || null });
      await refresh({ anchor: taskAnchor(day, task.id) });
      toast("Feedback saved.");
    } catch (e) { saved.textContent = e.message; }
    finally { save.disabled = false; }
  }, "btn tiny");
  const details = planDisclosure(`${day}/${task.id}/feedback`, "Study feedback (optional)",
    h("div", { class: "feedback-fields" }, h("label", null, "Actual time (min)", minutes),
      h("label", null, "Understanding", understanding), save, saved));
  details.classList.add("task-feedback");
  return details;
}

// From the plan to the timer: the next focus is about this task (it does not start by itself).
async function focusOnTask(task, day) {
  const choices = await focusCourses();
  const key = task.course_key || "other";
  timer.draft = { course_key: key, course: courseName(choices.names, key, task.course), title: task.title,
                  plan_date: day, plan_task: task.id };
  timer.mode = "focus";
  if (timer.state && timer.state.active && !isBreak(timer.state.active.mode)) {
    try { await timerAction({ action: "task", task: timer.draft }); } catch (e) { toast(e.message, true); }
  }
  location.hash = "#/focus";
}

function practiceBox(practice) {
  const total = Math.max(0, Math.min(40, Number(practice.tests_total) || 0));
  const checked = practice.attempt_state === "attempted" && practice.tests_passed !== null && practice.tests_passed !== undefined;
  const passed = checked ? Math.max(0, Number(practice.tests_passed) || 0) : 0;
  const level = Math.max(0, Math.min(5, Number(practice.difficulty) || 0));
  const checkedAt = practice.checked_at ? new Date(practice.checked_at) : null;
  const meta = [
    practice.attempt_state === "untouched" ? "Latest check · Starter code unchanged" : checked ? `Latest check · ${passed} / ${total} tests passed` : "No verified test result yet",
    !checked && total ? countText(total, "test") : null,
    level ? `Difficulty ${level}/3` : null,
    checkedAt && !isNaN(checkedAt) ? `Checked ${shortDate(isoDate(checkedAt))} ${timeLabel(checkedAt)}` : null,
  ].filter(Boolean).join(" · ");
  return h("div", { class: "code" },
    h("div", { class: "tests" }, Array.from({ length: total }, (_, i) => h("i", { class: i < passed ? "pass" : "" }))),
    h("span", { class: "meta" }, meta),
    practice.record_note ? h("span", { class: "muted small" }, practice.record_note) : null,
    practice.error ? h("span", { class: "muted small" }, String(practice.error)) : null,
    practice.folder_missing ? h("span", { class: "muted small" }, "Exercise folder missing") : practice.folder ? button("Open folder", () => openFolder(practice.folder), "btn tiny") : null);
}

// Moodle calendar events (from the last check) go between the plan's own items by date and time;
// the plan's order is kept otherwise, and undated plan items stay where the plan put them.
function mergeUpcoming(planned, extra) {
  const out = planned.slice();
  for (const item of extra) {
    const at = out.findIndex(u => u.date && (u.date > item.date || (u.date === item.date && (u.time || "") > item.time)));
    out.splice(at < 0 ? out.length : at, 0, item);
  }
  return out;
}

function planAside(plan, today) {
  const aside = h("aside");
  const calendar = plan.moodle_calendar || {};
  const upcoming = mergeUpcoming((plan.upcoming || []).filter(u => u && (u.date || u.date_text) && u.title),
    (calendar.items || []).filter(u => u && u.date && u.title));
  if (upcoming.length || calendar.error) {
    const upcomingRow = item => {
      const { days, label } = upcomingTiming(item, today);
      return h("div", { class: "up " + courseClass(item.course_key) + (days !== null && days <= 7 && item.kind !== "registration" ? " soon" : "") },
        h("div", { class: "when" }, h("b", null, days === null ? "—" : days < 0 ? "—" : days === 0 ? "0" : String(days)), h("span", null, days === null ? "TBD" : days < 0 ? "Overdue" : days === 0 ? "Today" : days === 1 ? "day left" : "days left")),
        h("div", { class: "what" }, [item.course, item.title].filter(Boolean).join(" · "),
          h("small", null, [label, item.note].filter(Boolean).join(" · ")), item.url ? external(item.url, "View source ↗") : null));
    };
    const future = upcoming.filter(item => upcomingTiming(item, today).days === null || upcomingTiming(item, today).days >= 0);
    const expired = upcoming.filter(item => upcomingTiming(item, today).days !== null && upcomingTiming(item, today).days < 0);
    aside.append(h("div", { class: "pcard" }, h("h3", null, "Upcoming"), future.map(upcomingRow),
      !future.length ? h("p", { class: "muted small" }, "No upcoming items in this plan.") : null,
      calendar.checked_at ? h("p", { class: "muted small" }, `Moodle calendar last checked ${berlinStamp(calendar.checked_at)}.`) : null,
      calendar.error ? h("p", { class: "muted small" }, calendar.error) : null,
      expired.length ? planDisclosure(`${plan.date}/expired`, `Overdue items (${expired.length})`, expired.map(upcomingRow)) : null));
  }
  const progress = (plan.week_progress || []).filter(p => p && p.course);
  if (progress.length) {
    // Each cell fills by the share of this week's pieces that are done (half counts half), so
    // every tick shows; plans written before the counts existed fall back to the three states.
    const pip = (p, kind) => {
      const c = p.counts && p.counts[kind];
      if (!c) return h("span", { class: "pip " + (p[kind] === "done" || p[kind] === "half" ? p[kind] : "") });
      if (!c.total) return h("span", { class: "pip none", title: "No tasks this week" });
      const share = Math.round((c.done + c.half / 2) / c.total * 100);
      const el = h("span", { class: "pip " + (share >= 100 ? "done" : share > 0 ? "part" : ""),
        title: `${c.done} / ${c.total} done` + (c.half ? `, ${c.half} partly done` : "") });
      el.style.setProperty("--p", share);
      return el;
    };
    aside.append(h("div", { class: "pcard" }, h("h3", null, "This week's progress"),
      h("div", { class: "prog" }, h("span"), h("span", { class: "hd" }, "Lectures"), h("span", { class: "hd" }, "Exercises"),
        h("span", { class: "hd" }, "Optional"),
        progress.map(p => [h("button", { type: "button", class: "name " + courseClass(p.course_key),
            title: `View ${p.course} tasks for the selected date`, onclick: () => jumpToCourse(p.course_key, p.course) }, h("i"), p.course),
          pip(p, "lecture"), pip(p, "exercise"), pip(p, "extension")])),
      h("p", { class: "muted small prog-note" }, "Select a course to see its tasks. Hover over the progress markers for counts.")));
  }
  const debts = ((plan.debt && plan.debt.by_course) || []).filter(d => d && d.hours > 0);
  if (debts.length) {
    const most = Math.max(...debts.map(d => d.hours));
    aside.append(h("div", { class: "pcard" }, h("h3", null, `Carryover details · ${plan.debt.total_hours ?? "—"} h`),
      debts.map(d => {
        const fill = h("i");
        fill.style.width = Math.max(4, d.hours / most * 100) + "%";
        return h("div", { class: "debt-row " + courseClass(d.course_key) }, h("span", null, d.course),
          h("span", { class: "track" }, fill), h("b", null, String(d.hours)));
      }),
      h("p", { class: "muted small prog-note" }, "Totals count outstanding required work once per original task.")));
  }
  const feedback = plan.learning_feedback;
  if (feedback && feedback.courses && feedback.courses.length) {
    aside.append(h("div", { class: "pcard" }, h("h3", null, "Study feedback from the last seven days"),
      feedback.courses.map(c => h("p", { class: "small" }, c.course || c.course_key, " · ", countText(c.observations, "response"),
        c.difficult ? `, ${c.difficult} marked difficult or not understood` : "",
        c.suggested_time_factor ? `· allow about ${c.suggested_time_factor}× the original estimate for similar tasks` : "")),
      h("p", { class: "muted small" }, "Use these estimates when reviewing the next plan.")));
  }
  return aside;
}

// ---------------------------------------------------------------- pomodoro timer (all pages)
// The timer itself lives in the planner folder (focus.py): this page only sends actions and
// counts down from the server's timestamps, so reloads, other pages, closed tabs and sleep
// never lose or double a record. Title and the sidebar badge show the time on every page.

const MODE_NAMES = { focus: "Focus", stopwatch: "Stopwatch", short: "Short break", long: "Long break" };
const REASONS = [["phone", "Phone"], ["social", "Social media"], ["tired", "Fatigue"], ["errand", "Errand"], ["other", "Other"]];
const REASON_NAMES = Object.fromEntries(REASONS);
const STOPWATCH_LIMIT = 3 * 3600;
const BASE_TITLE = document.title;
const timer = { state: null, offset: 0, interval: null, endTimer: null, settling: false, render: null, tickView: null,
                draft: null, mode: null, audio: null };

function pad2(n) { return String(n).padStart(2, "0"); }
function clockText(seconds) {
  const s = Math.max(0, Math.round(seconds));
  const hh = Math.floor(s / 3600);
  return hh ? `${hh}:${pad2(Math.floor(s % 3600 / 60))}:${pad2(s % 60)}` : `${pad2(Math.floor(s / 60))}:${pad2(s % 60)}`;
}
function durText(seconds) {
  const m = Math.floor((Number(seconds) || 0) / 60);  // never claim a minute that was not reached
  if (m < 1) return seconds > 0 ? "Under 1 min" : "0 min";
  if (m < 60) return `${m} min`;
  return m % 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m / 60} h`;
}
// [number, unit] for the big digits of a stat card.
function durParts(seconds) {
  const s = Number(seconds) || 0;
  if (s < 3600) return [String(Math.round(s / 60)), "min"];
  const hours = s / 3600;
  return [String(hours >= 100 ? Math.round(hours) : Math.round(hours * 10) / 10), "h"];
}
function clockOf(iso) { return timeLabel(new Date(iso)); }

function timerNow() { return Date.now() + timer.offset; }
function timerElapsed() {
  const a = timer.state && timer.state.active;
  if (!a) return 0;
  return a.elapsed + (a.paused ? 0 : Math.max(0, (timerNow() - Date.parse(timer.state.now)) / 1000));
}
function timerRemaining() {
  const a = timer.state && timer.state.active;
  return a ? (a.planned_seconds || STOPWATCH_LIMIT) - timerElapsed() : null;
}
function isBreak(mode) { return mode === "short" || mode === "long"; }

async function timerCall(path, body) {
  const state = await api(path, body);
  timerApply(state);
  return state;
}
function timerAction(body) { return timerCall("/focus/action", body); }

function timerApply(state) {
  timer.state = state;
  timer.offset = Date.parse(state.now) - Date.now();
  timer.settling = false;
  clearTimeout(timer.endTimer);
  clearInterval(timer.interval);
  const a = state.active;
  if (a) {
    timer.interval = setInterval(timerTick, 1000);
    // A one-off timeout fires on time even when the 1 s interval is throttled in a background tab.
    if (!a.paused) timer.endTimer = setTimeout(timerSettle, Math.max(0, timerRemaining() * 1000) + 400);
  }
  for (const event of state.events || []) timerEvent(event);
  timerTick();
  if (timer.render) timer.render();
}

// Time is up: ask the server, which records the session at the moment it really ended.
function timerSettle() {
  if (timer.settling) return;
  timer.settling = true;
  timerCall("/focus").catch(() => { setTimeout(() => { timer.settling = false; }, 30000); });
}

function timerTick() {
  const a = timer.state && timer.state.active;
  const badge = $("#nav-timer");
  if (!a) {
    document.title = BASE_TITLE;
    if (badge) badge.hidden = true;
  } else {
    const remaining = timerRemaining();
    const text = clockText(a.mode === "stopwatch" ? timerElapsed() : remaining);
    document.title = `${a.paused ? "⏸ " : ""}${text} ${MODE_NAMES[a.mode]} · TUM Study Helper`;
    if (badge) {
      badge.hidden = false;
      badge.textContent = (a.paused ? "Paused " : "") + text;
      badge.classList.toggle("brk", isBreak(a.mode));
    }
    if (!a.paused && remaining <= 0) timerSettle();
  }
  if (timer.tickView) timer.tickView();
}

function timerEvent(event) {
  const ended = Date.parse(event.type === "focus_done" ? event.session.end : event.end);
  const fresh = timerNow() - ended < 120000;
  if (event.type === "focus_done") {
    const s = event.session;
    const what = s.task && (s.task.title || s.task.course) ? " · " + (s.task.title || s.task.course) : "";
    if (s.kind === "stopwatch") {
      toast(`The stopwatch stopped at its 3-hour limit and saved ${durText(s.focus_seconds)}.`);
    } else if (fresh) {
      alertUser("Focus session complete", `${durText(s.focus_seconds)} of focus${what}.` + (timer.state.active ? "Your break has started." : "Take a short break."));
    } else {
      toast(`Saved a focus session completed at ${clockOf(s.end)} (${durText(s.focus_seconds)}${what}).`);
    }
  } else if (fresh) {
    alertUser("Break complete", "Ready for the next focus session.");
    if (timer.state.settings.auto_focus && !timer.state.active && timerNow() - ended < 15000) {
      timerAction({ action: "start", mode: "focus", task: timer.state.last_task || {} }).catch(e => toast(e.message, true));
    }
  }
}

function alertUser(title, body) {
  const settings = timer.state.settings;
  if (settings.sound) chime();
  if (settings.notify && "Notification" in window && Notification.permission === "granted") {
    try { new Notification(title, { body, icon: "icon.png", tag: "tum-focus" }); } catch (e) { /* the toast still shows */ }
  }
  toast(`${title} · ${body}`);
}

// Three soft rising notes, generated (no sound files to load).
function chime() {
  try {
    const ctx = timer.audio = timer.audio || new AudioContext();
    [660, 880, 990].forEach((freq, i) => {
      const at = ctx.currentTime + i * 0.22;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, at);
      gain.gain.exponentialRampToValueAtTime(0.22, at + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, at + 0.6);
      osc.connect(gain).connect(ctx.destination);
      osc.start(at);
      osc.stop(at + 0.65);
    });
  } catch (e) { /* no audio on this computer */ }
}

// Browsers allow sound and the notification prompt only after a click, so ask on "start".
function primeAlerts() {
  try { timer.audio = timer.audio || new AudioContext(); timer.audio.resume(); } catch (e) { /* no audio */ }
  const settings = timer.state && timer.state.settings;
  if (settings && settings.notify && "Notification" in window && Notification.permission === "default") {
    Notification.requestPermission().catch(() => null);
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && token()) timerCall("/focus").catch(() => null);
});

// ---------------------------------------------------------------- courses for focus records
// The course map's folder names ("INHN0002 Fundamentals of Programming") give short English names.

const EXTRA_COURSES = [["research", "Research"], ["other", "Other"]];
let courseChoices = null;
async function focusCourses() {
  if (courseChoices) return courseChoices;
  let entries = [];
  try { entries = (await courseMap()).entries || []; } catch (e) { /* only research and other */ }
  const names = new Map();
  const active = [];
  for (const entry of entries) {
    const folder = String(entry.folder || "").split(/[\\/]/).pop();
    const [key, ...rest] = folder.split(" ");
    if (!/^[A-Za-z0-9_-]{1,40}$/.test(key || "") || names.has(key)) continue;
    names.set(key, rest.join(" ") || entry.title || key);
    if (!entry.completed) active.push([key, names.get(key)]);
  }
  active.sort((a, b) => a[1].localeCompare(b[1], "en", { sensitivity: "base", numeric: true }) || a[0].localeCompare(b[0]));
  for (const [key, name] of EXTRA_COURSES) { names.set(key, name); active.push([key, name]); }
  courseChoices = { names, active };
  return courseChoices;
}
function courseName(names, key, fallback) { return names.get(key || "other") || fallback || key || "Other"; }

function courseSelect(choices, value, blank = "Select a course…") {
  const select = h("select", { class: "field", "aria-label": "Course" }, h("option", { value: "" }, blank),
    choices.active.map(([key, name]) => h("option", { value: key }, name)));
  if (value && !choices.active.some(([key]) => key === value)) select.append(h("option", { value }, courseName(choices.names, value)));
  select.value = value || "";
  return select;
}

// What the next or running focus is about: a course (clicking it again clears it) plus optional free text.
// A task sent here from a plan page keeps its plan link while its course stays selected.
async function taskPicker() {
  const choices = await focusCourses();
  let chosen = "";
  let linked = null;
  const chips = h("div", { class: "course-chips", role: "group", "aria-labelledby": "focus-picker-label" });
  const title = h("input", { class: "field", maxlength: "120", placeholder: "What are you working on? (optional)", "aria-label": "Task details" });
  const current = () => {
    const task = { title: title.value.trim() || null };
    if (!chosen) return task;
    const plan = linked && linked.course_key === chosen ? linked : null;
    Object.assign(task, { course_key: chosen, course: courseName(choices.names, chosen, plan && plan.course) });
    if (plan) Object.assign(task, { title: task.title || plan.title || null, plan_date: plan.plan_date, plan_task: plan.plan_task });
    return task;
  };
  const save = () => {
    timer.draft = current();
    if (timer.state && timer.state.active && !isBreak(timer.state.active.mode)) {
      timerAction({ action: "task", task: timer.draft }).catch(e => toast(e.message, true));
    } else if (timer.render) timer.render();
  };
  const mark = () => {
    for (const chip of chips.children) {
      const on = chip.dataset.key === chosen;
      chip.classList.toggle("on", on);
      chip.setAttribute("aria-pressed", String(on));
    }
  };
  const chip = (key, name) => h("button", { type: "button", class: "course-chip " + courseClass(key), "data-key": key,
    onclick: () => { chosen = chosen === key ? "" : key; mark(); save(); } }, h("i"), name);
  chips.append(...choices.active.map(([key, name]) => chip(key, name)));
  // Arrow keys, Home and End move between courses (Tab still reaches each one).
  chips.addEventListener("keydown", e => {
    const list = [...chips.children];
    const at = list.indexOf(document.activeElement);
    const to = { ArrowRight: at + 1, ArrowDown: at + 1, ArrowLeft: at - 1, ArrowUp: at - 1, Home: 0, End: list.length - 1 }[e.key];
    if (at < 0 || to === undefined) return;
    e.preventDefault();
    list[(to + list.length) % list.length].focus();
  });
  title.addEventListener("change", save);
  const set = task => {
    task = task || {};
    chosen = task.course_key || "";
    linked = task.plan_task ? task : null;
    if (chosen && ![...chips.children].some(c => c.dataset.key === chosen)) {
      chips.append(chip(chosen, courseName(choices.names, chosen, task.course)));
    }
    mark();
    title.value = task.title || "";
  };
  mark();
  const element = h("div", { class: "picker focus-picker", id: "focus-picker" },
    h("div", { class: "picker-label", id: "focus-picker-label" }, "Focus on"), chips, title);
  return { element, set, current, editing: () => document.activeElement === title };
}

function currentTask() {
  const s = timer.state;
  if (s && s.active && !isBreak(s.active.mode)) return s.active.task || {};
  return timer.draft || (s && s.last_task) || {};
}

// ---------------------------------------------------------------- page: pomodoro

function viewFocus() {
  const holder = h("div");
  show(holder);
  load(holder, async () => {
    await timerCall("/focus");
    return focusPage(await taskPicker());
  });
}

function focusPage(picker) {
  const R = 92, CIRC = 2 * Math.PI * R;
  const TICK_R = 82, TICK_STEP = 2 * Math.PI * TICK_R / 12, TICK_W = 1.6;
  const NS = "http://www.w3.org/2000/svg";
  const ring = document.createElementNS(NS, "svg");
  ring.setAttribute("viewBox", "0 0 200 200");
  ring.setAttribute("class", "ring");
  ring.setAttribute("aria-hidden", "true");
  const circle = (cls, r = R) => {
    const c = document.createElementNS(NS, "circle");
    for (const [k, v] of Object.entries({ cx: 100, cy: 100, r, class: cls })) c.setAttribute(k, v);
    ring.append(c);
    return c;
  };
  circle("track");
  const ticks = circle("ticks", TICK_R);
  ticks.setAttribute("stroke-dasharray", `${TICK_W} ${(TICK_STEP - TICK_W).toFixed(4)}`);
  ticks.setAttribute("stroke-dashoffset", String(TICK_W / 2));
  ticks.setAttribute("transform", "rotate(-90 100 100)");
  const arc = circle("arc");
  arc.setAttribute("stroke-dasharray", String(CIRC));
  arc.setAttribute("transform", "rotate(-90 100 100)");

  const clock = h("div", { class: "clock", role: "timer", "aria-live": "off" });
  const label = h("div", { class: "clock-label" });
  const modes = h("div", { class: "seg modes", role: "group", "aria-label": "Timer mode" });
  const lengths = h("div", { class: "seg lengths", role: "group", "aria-label": "Focus duration" });
  const controls = h("div", { class: "controls" });
  const cycle = h("div", { class: "cycle" });
  // The chosen course: the picker while it can be chosen, one line while a focus runs (with Change to reopen it).
  let changing = false;
  const taskText = h("span", { class: "task-text" });
  const changeButton = h("button", { type: "button", class: "btn ghost tiny task-change", "aria-controls": "focus-picker",
    onclick: () => { changing = !changing; render(); } });
  const taskLine = h("div", { class: "task-line" }, taskText, changeButton);
  const card = h("section", { class: "timer-card", "aria-label": "Focus timer" },
    h("div", { class: "timer-head" }, modes, lengths),
    h("div", { class: "dial" }, ring, h("div", { class: "dial-text" }, clock, label)), taskLine, picker.element, controls, cycle,
    h("div", { class: "timer-foot" },
      button("Full screen", () => toggleZen(), "btn ghost tiny zen-toggle"),
      button("Settings", () => focusSettings(), "btn ghost tiny")));

  const goalBox = h("div");
  const records = h("div");
  const pieBox = h("div");
  let pieKey = "";
  const aside = h("aside", { class: "focus-aside" },
    h("div", { class: "pcard" }, h("h3", null, "Today"), goalBox),
    h("div", { class: "pcard" }, h("h3", null, "Today's sessions"), records,
      h("p", { class: "small" }, h("a", { href: "#/stats" }, "View all focus stats"))),
    h("div", { class: "pcard focus-pie-card" }, h("h3", null, "Today's focus by course"), pieBox));

  const shownMode = () => (timer.state.active ? timer.state.active.mode : timer.mode || timer.state.next_mode || "focus");
  const fullSeconds = mode => mode === "stopwatch" ? 0 : timer.state.settings[mode + "_minutes"] * 60;

  const tickView = () => {
    const s = timer.state;
    const a = s.active;
    const mode = shownMode();
    let shown, progress;
    if (a) {
      const elapsed = timerElapsed();
      shown = a.mode === "stopwatch" ? elapsed : timerRemaining();
      progress = a.mode === "stopwatch" ? (elapsed % 3600) / 3600 : Math.min(1, elapsed / a.planned_seconds);
    } else {
      shown = fullSeconds(mode);
      progress = 0;
    }
    clock.textContent = clockText(shown);
    arc.setAttribute("stroke-dashoffset", String(CIRC * (1 - progress)));
    arc.classList.toggle("empty", progress <= 0);
    card.dataset.mode = isBreak(mode) ? "break" : "focus";
    card.dataset.run = a ? (a.paused ? "paused" : "running") : "idle";
    const live = a && !isBreak(a.mode) ? timerElapsed() : 0;
    renderGoal(goalBox, s, live);
    pieKey = renderTodayPie(pieBox, s, live, courseChoices && courseChoices.names, pieKey);
  };

  const render = () => {
    const s = timer.state;
    const a = s.active;
    const mode = shownMode();
    modes.replaceChildren(...Object.entries(MODE_NAMES).map(([key, name]) => h("button", {
      type: "button", class: key === mode ? "on" : "", disabled: !!a, "aria-pressed": String(key === mode),
      onclick: () => { timer.mode = key; render(); } }, name)));
    // Focus length: a few common choices plus any length; the choice becomes the default.
    const current = s.settings.focus_minutes;
    lengths.hidden = !!a || mode !== "focus";
    // Narrow cards show only the number ("25"); the button's name always says the full length.
    lengths.replaceChildren(...[...new Set([...FOCUS_LENGTHS, current])].sort((x, y) => x - y).map(m => {
      const text = m === 60 ? "1 h" : `${m} min`;
      return h("button", { type: "button", class: m === current ? "on" : "", "aria-pressed": String(m === current),
        "aria-label": text, onclick: () => setFocusLength(m) },
        h("span", { class: "len-wide" }, text), h("span", { class: "len-narrow" }, String(m)));
    }), h("button", { type: "button", onclick: () => customFocusLength(current) }, "Custom…"));
    label.textContent = a ? (a.paused ? "Paused" : MODE_NAMES[a.mode] + " in progress")
      : mode === "stopwatch" ? "Stopwatch · 3 h limit" : `${MODE_NAMES[mode]} ${s.settings[mode + "_minutes"]} min`;

    const running = !!a && !isBreak(a.mode);
    if (!running) changing = false;
    const task = isBreak(mode) ? null : currentTask();
    const named = task && (task.title || task.course);
    card.dataset.picker = !isBreak(mode) && (!running || changing) ? "open" : "closed";
    card.dataset.line = isBreak(mode) || running ? "show" : "hide";
    taskText.replaceChildren(isBreak(mode) ? h("span", { class: "muted" }, "Step away from the screen, get some water, and stretch.")
      : named ? h("span", { class: "task-chip " + courseClass(task.course_key) }, h("i"), [task.course, task.title].filter(Boolean).join(" · "))
      : h("span", { class: "muted" }, "No course selected"));
    changeButton.hidden = !running;
    changeButton.textContent = changing ? "Close picker" : "Change";
    changeButton.setAttribute("aria-expanded", String(changing));
    if (!picker.editing()) picker.set(currentTask());

    const startButton = button(`Start ${MODE_NAMES[mode].toLowerCase()}`, async () => {
      primeAlerts();
      try { await timerAction({ action: "start", mode, task: isBreak(mode) ? {} : currentTask() }); timer.mode = null; }
      catch (e) { toast(e.message, true); }
    }, "btn primary big");
    const act = (text, body, cls = "btn big") => button(text, () => timerAction(body).catch(e => toast(e.message, true)), cls);
    if (!a) controls.replaceChildren(startButton);
    else if (isBreak(a.mode)) {
      controls.replaceChildren(a.paused ? act("Resume", { action: "resume" }, "btn primary big") : act("Pause", { action: "pause" }),
        act("Skip break", { action: "stop" }));
    } else {
      controls.replaceChildren(a.paused ? act("Resume", { action: "resume" }, "btn primary big") : act("Pause", { action: "pause" }),
        button(a.mode === "stopwatch" ? "Stop and save" : "End early", () => stopFocus(), "btn big"),
        button("Discard", () => discardFocus(), "btn ghost big"));
    }
    const every = s.settings.long_every;
    const done = s.today.cycle;
    const inRound = done % every || (done ? every : 0);
    cycle.replaceChildren(h("span", { class: "dots" }, Array.from({ length: every }, (_, i) => h("i", { class: i < inRound ? "on" : "" }))),
      h("span", null, done ? `${countText(done, "session")} completed today` : "No completed sessions today",
        a ? "" : ` · Next ${MODE_NAMES[s.next_mode] || "Focus"}`));
    records.replaceChildren(...(s.today.records.length ? s.today.records.map(r => recordLine(r, courseChoices && courseChoices.names))
      : [h("p", { class: "muted small" }, "No sessions yet.")]));
    pieKey = "";
    tickView();
  };

  timer.render = render;
  timer.tickView = tickView;
  render();
  return h("div", { class: "focus-page" }, h("div", { class: "focus-grid" }, card, aside));
}

const FOCUS_LENGTHS = [25, 35, 45, 60];

async function setFocusLength(minutes) {
  if (minutes === timer.state.settings.focus_minutes) return;
  try { await timerCall("/focus/settings", { changes: { focus_minutes: minutes } }); }
  catch (e) { toast(e.message, true); }
}

async function customFocusLength(current) {
  const input = h("input", { type: "number", class: "field num-field", step: "5", inputmode: "numeric", "aria-label": "Focus time (min)" });
  input.value = current;
  const ok = await confirmDialog("Custom focus duration", [h("label", { class: "form-row inline" }, h("span", null, "Focus duration"),
    h("span", null, input, " min")), h("p", { class: "muted small" }, "Choose 1 to 180 minutes. This applies to future focus sessions.")], "Confirm");
  const minutes = Number(input.value);
  if (!ok) return;
  if (!Number.isInteger(minutes) || minutes < 1 || minutes > 180) { toast("Enter a whole number from 1 to 180 minutes.", true); return; }
  setFocusLength(minutes);
}

function renderGoal(box, state, live) {
  const goal = state.settings;
  const seconds = state.today.focus_seconds + live;
  const bar = share => { const i = h("i"); i.style.width = Math.min(100, share * 100) + "%"; return h("div", { class: "bar" }, i); };
  box.replaceChildren(
    h("div", { class: "goal-row" }, h("span", null, "Focus sessions"), h("b", null, `${state.today.pomodoros} / ${goal.goal_pomodoros}`)),
    bar(state.today.pomodoros / goal.goal_pomodoros),
    h("div", { class: "goal-row" }, h("span", null, "Focus time"), h("b", null, `${durText(seconds)} / ${durText(goal.goal_minutes * 60)}`)),
    bar(seconds / (goal.goal_minutes * 60)));
}

const PIE_SLOTS = ["pie-c0", "pie-c1", "pie-c2", "pie-c3", "pie-c4", "pie-c5", "pie-c6", "pie-c7"];
const PIE_CLASS_SLOT = { "c-iti": "pie-c0", "c-ds": "pie-c1", "c-an": "pie-c3", "c-ca": "pie-c4",
                         "c-en": "pie-c5", "c-db": "pie-c6", "c-ai": "pie-c7" };

function todayPieSlices(state, live, names) {
  const records = state.today.records || [];
  const rawSum = records.reduce((sum, r) => sum + (Number(r.focus_seconds) || 0), 0);
  const crossCut = Math.max(0, rawSum - (Number(state.today.focus_seconds) || 0));
  const groups = new Map();
  const add = (task, sec) => {
    if (sec <= 0) return;
    const t = task || {};
    const key = t.course_key ? "c:" + t.course_key : t.course ? "n:" + t.course : t.title ? "t:" + t.title : "none";
    const label = t.course_key ? (names ? courseName(names, t.course_key, t.course) : (t.course || t.course_key))
      : (t.course || t.title || "No course");
    const hit = groups.get(key) || { key, courseKey: t.course_key || "", label, seconds: 0 };
    hit.seconds += sec;
    groups.set(key, hit);
  };
  records.forEach((r, idx) => {
    const full = Number(r.focus_seconds) || 0;
    const sec = idx === records.length - 1 ? Math.max(0, full - crossCut) : full;
    add(r.task, sec);
  });
  const liveSec = Math.floor(Number(live) || 0);
  if (liveSec > 0 && state.active && !isBreak(state.active.mode)) add(state.active.task, liveSec);
  const slices = [...groups.values()].sort((a, b) => b.seconds - a.seconds || a.label.localeCompare(b.label));
  const used = new Set();
  slices.forEach((s, i) => {
    const preferred = courseClass(s.courseKey);
    const mapped = PIE_CLASS_SLOT[preferred];
    if (preferred && !used.has(preferred) && (!mapped || !used.has(mapped))) {
      s.cls = preferred;
      used.add(preferred);
      if (mapped) used.add(mapped);
    } else {
      const slot = PIE_SLOTS.find(c => !used.has(c)) || PIE_SLOTS[i % PIE_SLOTS.length];
      s.cls = slot;
      used.add(slot);
    }
  });
  return slices;
}

function renderTodayPie(box, state, live, names, prevKey) {
  const NS = "http://www.w3.org/2000/svg";
  const liveSec = Math.floor(Number(live) || 0);
  const total = (Number(state.today.focus_seconds) || 0) + liveSec;
  const sig = `${state.today.date}|${state.today.records.length}|${state.today.focus_seconds}|${Math.floor(liveSec / 15)}|${names ? names.size : 0}`;
  if (sig === prevKey) {
    const totalEl = box.querySelector(".pie-total-val");
    if (totalEl) totalEl.textContent = durText(total);
    return prevKey;
  }
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 140 140");
  svg.setAttribute("class", "pie-svg");
  svg.setAttribute("aria-hidden", "true");

  if (total <= 0) {
    const emptyCircle = document.createElementNS(NS, "circle");
    for (const [k, v] of Object.entries({ cx: 70, cy: 70, r: 58, class: "pie-empty" })) emptyCircle.setAttribute(k, v);
    svg.append(emptyCircle);
    box.replaceChildren(h("div", { class: "focus-pie is-empty" },
      h("div", { class: "pie-wrap" }, svg, h("span", { class: "pie-zero" }, "0%")),
      h("div", { class: "pie-meta" },
        h("div", { class: "pie-total" }, h("span", { class: "k" }, "Total focus today"), h("b", { class: "pie-total-val" }, "0 min")),
        h("p", { class: "muted small" }, "Course breakdown appears after a focus session."))));
    return sig;
  }

  const slices = todayPieSlices(state, liveSec, names);
  const sliceSum = slices.reduce((sum, s) => sum + s.seconds, 0) || total;
  const CX = 70, CY = 70, R = 62;
  let angle = -Math.PI / 2;
  for (const s of slices) {
    const ratio = s.seconds / sliceSum;
    const pctText = ratio * 100 < 1 ? "<1%" : `${Math.round(ratio * 100)}%`;
    s.pctText = pctText;
    s.tip = `${s.label} · ${durText(s.seconds)} (${pctText})`;
    if (slices.length === 1) {
      const c = document.createElementNS(NS, "circle");
      for (const [k, v] of Object.entries({ cx: CX, cy: CY, r: R, class: "pie-slice " + s.cls, "data-tip": s.tip })) c.setAttribute(k, v);
      svg.append(c);
    } else {
      const next = angle + ratio * Math.PI * 2;
      const x0 = (CX + R * Math.cos(angle)).toFixed(3), y0 = (CY + R * Math.sin(angle)).toFixed(3);
      const x1 = (CX + R * Math.cos(next)).toFixed(3), y1 = (CY + R * Math.sin(next)).toFixed(3);
      const large = next - angle > Math.PI ? 1 : 0;
      const p = document.createElementNS(NS, "path");
      p.setAttribute("d", `M ${CX} ${CY} L ${x0} ${y0} A ${R} ${R} 0 ${large} 1 ${x1} ${y1} Z`);
      p.setAttribute("class", "pie-slice " + s.cls);
      p.setAttribute("data-tip", s.tip);
      svg.append(p);
      angle = next;
    }
  }

  box.replaceChildren(h("div", { class: "focus-pie" },
    h("div", { class: "pie-wrap" }, svg),
    h("div", { class: "pie-meta" },
      h("div", { class: "pie-total" }, h("span", { class: "k" }, "Total focus today"), h("b", { class: "pie-total-val" }, durText(total))),
      h("div", { class: "pie-legend" }, slices.map(s => h("div", { class: "pie-row", "data-tip": s.tip },
        h("i", { class: "swatch " + s.cls }),
        h("span", { class: "name" }, s.label),
        h("span", { class: "dur" }, durText(s.seconds)),
        h("b", { class: "pct" }, s.pctText)))))));
  return sig;
}

function recordStatus(r) {
  if (r.kind === "manual") return chip("Manual entry", "accent");
  if (r.kind === "stopwatch") return chip(r.auto_stopped ? "Stopwatch · Auto-stopped" : "Stopwatch");
  if (r.completed) return chip("Completed", "ok");
  return chip("Interrupted" + (r.reason ? " · " + REASON_NAMES[r.reason] : ""), "warn");
}

function recordLine(r, names) {
  const task = r.task || {};
  return h("div", { class: "record " + courseClass(task.course_key) },
    h("span", { class: "when" }, `${clockOf(r.start)}–${clockOf(r.end)}`),
    h("span", { class: "what" }, h("i"), task.title || (names ? courseName(names, task.course_key, task.course) : task.course) || "Unnamed task",
      task.title && task.course ? h("small", null, task.course) : null),
    h("span", { class: "dur" }, durText(r.focus_seconds)), recordStatus(r));
}

async function stopFocus() {
  const a = timer.state.active;
  if (!a) return;
  if (a.mode === "stopwatch") { timerAction({ action: "stop" }).catch(e => toast(e.message, true)); return; }
  const elapsed = timerElapsed();
  const reason = h("select", { class: "field", "aria-label": "Interruption reason" }, h("option", { value: "" }, "Skip for now"),
    REASONS.map(([value, text]) => h("option", { value }, text)));
  const ok = await confirmDialog("End this focus session early?", [
    h("p", null, `Focus time so far · ${durText(elapsed)}.`, elapsed >= 60 ? "Time will count toward focus stats. Only full sessions count toward the session goal." : "The minimum time to save a session is 1 minute."),
    elapsed >= 60 ? h("label", { class: "form-row" }, "Reason for ending early (optional)", reason) : null], "End session");
  if (!ok) return;
  try {
    const result = await timerAction({ action: "stop", reason: reason.value || null });
    toast(result.saved ? `Saved ${durText(result.saved.focus_seconds)}.` : "Session ended.");
  } catch (e) { toast(e.message, true); }
}

async function discardFocus() {
  const ok = await confirmDialog("Discard this session?", h("p", null, "Choose End early to keep the time already spent."), "Discard");
  if (ok) timerAction({ action: "discard" }).catch(e => toast(e.message, true));
}

function toggleZen(force) {
  const on = force === undefined ? !document.body.classList.contains("zen") : force;
  document.body.classList.toggle("zen", on);
  document.querySelectorAll(".zen-toggle").forEach(b => { b.textContent = on ? "Exit full screen" : "Full screen"; });
  try {
    if (on && !document.fullscreenElement) document.documentElement.requestFullscreen().catch(() => null);
    if (!on && document.fullscreenElement) document.exitFullscreen().catch(() => null);
  } catch (e) { /* the page-only full view still works */ }
}
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) toggleZen(false); });

// Space starts or pauses on the timer page (not while typing or on a button).
document.addEventListener("keydown", e => {
  if (e.key !== " " || !timer.render || e.target.closest("input, select, textarea, button, a, dialog")) return;
  e.preventDefault();
  const a = timer.state && timer.state.active;
  const controls = $(".controls .btn");
  if (!a && controls) controls.click();
  else if (a) timerAction({ action: a.paused ? "resume" : "pause" }).catch(err => toast(err.message, true));
});

async function focusSettings() {
  const s = timer.state.settings;
  const number = (key, text, unit) => {
    const input = h("input", { type: "number", class: "field num-field", step: "1", inputmode: "numeric", "aria-label": text });
    input.value = s[key];
    return [key, input, h("label", { class: "form-row inline" }, h("span", null, text), h("span", null, input, " ", unit))];
  };
  const check = (key, text) => {
    const input = h("input", { type: "checkbox" });
    input.checked = s[key];
    return [key, input, h("label", { class: "form-row check" }, input, text)];
  };
  const fields = [number("focus_minutes", "Focus", "min"), number("short_minutes", "Short break", "min"),
    number("long_minutes", "Long break", "min"), number("long_every", "Focus sessions before a long break", "sessions"),
    number("goal_pomodoros", "Daily focus session goal", "sessions"), number("goal_minutes", "Daily focus time goal", "min"),
    check("auto_break", "Start breaks automatically"), check("auto_focus", "Start focus sessions automatically after breaks"),
    check("sound", "Play a sound when the timer ends"), check("notify", "Show a browser notification when the timer ends")];
  const ok = await confirmDialog("Focus timer settings", h("div", { class: "settings-form" }, fields.map(f => f[2])), "Save");
  if (!ok) return;
  const changes = {};
  for (const [key, input] of fields) {
    const value = input.type === "checkbox" ? input.checked : Number(input.value);
    if (value !== s[key]) changes[key] = value;
  }
  if (!Object.keys(changes).length) return;
  try {
    await timerCall("/focus/settings", { changes });
    if (changes.notify) primeAlerts();
    toast("Settings saved.");
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- charts
// Plain HTML marks: every bar is a button with its own tooltip and accessible label.

const chartTip = h("div", { class: "chart-tip", role: "tooltip", hidden: true });
document.body.append(chartTip);
function showTip(target) {
  chartTip.textContent = target.dataset.tip;
  chartTip.hidden = false;
  const box = target.getBoundingClientRect();
  const tip = chartTip.getBoundingClientRect();
  chartTip.style.left = Math.max(8, Math.min(innerWidth - tip.width - 8, box.left + box.width / 2 - tip.width / 2)) + "px";
  chartTip.style.top = Math.max(8, box.top - tip.height - 8) + "px";
}
document.addEventListener("pointerover", e => {
  const target = e.target.closest && e.target.closest("[data-tip]");
  if (target) showTip(target); else chartTip.hidden = true;
});
document.addEventListener("focusin", e => { if (e.target.dataset && e.target.dataset.tip) showTip(e.target); else chartTip.hidden = true; });
document.addEventListener("scroll", () => { chartTip.hidden = true; }, true);

function columnChart(items, { label, tip, onPick, mark }) {
  const most = Math.max(1, ...items.map(i => i.seconds));
  return h("div", { class: "columns" }, items.map((item, index) => {
    const fill = h("i", { class: "fill" + (mark && mark(item) ? " mark" : "") });
    fill.style.height = (item.seconds ? Math.max(2, item.seconds / most * 100) : 0) + "%";
    const text = tip(item);
    return h(onPick ? "button" : "div", { type: onPick ? "button" : null, class: "col", "data-tip": text, "aria-label": text,
      onclick: onPick ? () => onPick(item) : null },
      h("span", { class: "plot" }, fill), h("span", { class: "lab" }, label(item, index) || " "));
  }));
}

function shareRows(rows) {
  const total = rows.reduce((sum, r) => sum + r.value, 0) || 1;
  const most = Math.max(1, ...rows.map(r => r.value));
  return h("div", { class: "hbars" }, rows.map(r => {
    const fill = h("i");
    fill.style.width = Math.max(2, r.value / most * 100) + "%";
    return h("div", { class: "hbar " + (r.cls || ""), "data-tip": `${r.name} · ${r.text}` },
      h("span", { class: "name" }, r.dot === false ? null : h("i", { class: "dot" }), r.name),
      h("span", { class: "track" }, fill),
      h("b", null, r.text), h("small", null, r.percent === false ? "" : Math.round(r.value / total * 100) + "%"));
  }));
}

function weekdayDate(text) { return DAY_WITH_DATE.format(localDay(text)); }

function heatmap(data, onPick) {
  const goal = data.goal.goal_minutes * 60;
  const start = localDay(data.heatmap.start);
  const grid = h("div", { class: "heat" });
  const months = h("div", { class: "heat-months" });
  const weeks = Math.ceil(data.heatmap.days.length / 7);
  grid.style.gridTemplateColumns = months.style.gridTemplateColumns = `repeat(${weeks}, var(--cell))`;
  let lastMonth = -1;
  let lastLabel = null;
  data.heatmap.days.forEach((seconds, i) => {
    const day = new Date(start);
    day.setDate(start.getDate() + i);
    const iso = isoDate(day);
    const level = !seconds ? 0 : seconds < goal * 0.25 ? 1 : seconds < goal * 0.5 ? 2 : seconds < goal ? 3 : 4;
    const text = `${weekdayDate(iso)} · ${seconds ? durText(seconds) : "No focus time"}`;
    const cell = h("button", { type: "button", class: "cell l" + level, "data-tip": text, "aria-label": text, onclick: () => onPick(iso) });
    cell.style.gridColumn = String(Math.floor(i / 7) + 1);
    cell.style.gridRow = String(i % 7 + 1);
    grid.append(cell);
    if (i % 7 === 0 && day.getMonth() !== lastMonth) {
      lastMonth = day.getMonth();
      const column = Math.floor(i / 7) + 1;
      // A partial first month would collide with the next label: keep the later one.
      if (lastLabel && column - lastLabel.column < 3) lastLabel.span.remove();
      const m = h("span", null, MONTH_SHORT.format(day));
      m.style.gridColumn = String(column);
      months.append(m);
      lastLabel = { column, span: m };
    }
  });
  const scroller = h("div", { class: "heat-scroll" }, months, grid);
  requestAnimationFrame(() => { scroller.scrollLeft = scroller.scrollWidth; });
  return [scroller, h("div", { class: "heat-legend" }, "Less", [0, 1, 2, 3, 4].map(l => h("i", { class: "cell l" + l })), "More",
    h("span", { class: "muted" }, ` · Darkest cells meet the ${durText(goal)} daily goal`))];
}

// ---------------------------------------------------------------- page: focus statistics

let statsPeriod = "week";
let statsAnchor = null;
let statsCustom = { start: "", end: "" };
const PERIODS = [["day", "Day"], ["week", "Week"], ["month", "Month"], ["year", "Year"], ["custom", "Custom"]];
const PREVIOUS_NAMES = { day: "the previous day", week: "the previous week", month: "the previous month", year: "the previous year", custom: "the previous period" };

function viewStats(tab) {
  const tabs = h("div", { class: "tabs" }, [["overview", "Overview", "#/stats"], ["history", "History", "#/stats/history"]].map(([key, text, href]) =>
    h("button", { type: "button", class: key === tab ? "on" : "", onclick: () => { location.hash = href; } }, text)));
  const body = h("div");
  show(pageHead("Focus stats", null, "Focus time counts active work. Only full focus sessions count as completed."), tabs, body);
  if (tab === "history") historyView(body); else statsView(body);
}

function rangeLabel(data) {
  const s = localDay(data.start);
  if (data.period === "day") return planDayLabel(data.start, data.today);
  if (data.period === "month") return MONTH_YEAR.format(s);
  if (data.period === "year") return String(s.getFullYear());
  return `${shortDate(data.start)} – ${shortDate(data.end)}` + (data.period === "custom" ? ` (${s.getFullYear()})` : "");
}

function shiftAnchor(data, step) {
  const d = localDay(data.anchor);
  if (data.period === "day") d.setDate(d.getDate() + step);
  else if (data.period === "week") d.setDate(d.getDate() + 7 * step);
  else if (data.period === "month") { d.setDate(1); d.setMonth(d.getMonth() + step); }
  else d.setFullYear(d.getFullYear() + step);
  return isoDate(d);
}

function statsView(body) {
  const rerender = () => { body.replaceChildren(); statsView(body); };
  const go = (period, anchor) => { statsPeriod = period; statsAnchor = anchor; rerender(); };
  const nav = h("div", { class: "day-nav" });
  const seg = h("div", { class: "seg" }, PERIODS.map(([key, text]) =>
    h("button", { type: "button", class: key === statsPeriod ? "on" : "", onclick: () => go(key, statsAnchor) }, text)));
  const toolbar = h("div", { class: "toolbar" }, seg, h("span", { class: "grow" }), nav);
  const content = h("div");
  append(body, [toolbar, content]);
  if (statsPeriod === "custom") {
    const today = isoDate(new Date());
    const from = h("input", { type: "date", class: "field", value: statsCustom.start || shiftDays(today, -29), "aria-label": "Start date" });
    const to = h("input", { type: "date", class: "field", value: statsCustom.end || today, "aria-label": "End date" });
    nav.append(from, "–", to, button("View", () => { statsCustom = { start: from.value, end: to.value }; rerender(); }, "btn tiny"));
    statsCustom = { start: from.value, end: to.value };
  }
  const query = statsPeriod === "custom"
    ? `period=custom&start=${statsCustom.start}&end=${statsCustom.end}`
    : `period=${statsPeriod}` + (statsAnchor ? "&date=" + statsAnchor : "");
  load(content, async () => {
    const [data, choices] = await Promise.all([api("/focus/stats?" + query), focusCourses()]);
    if (statsPeriod !== "custom") {
      const isNow = data.start <= data.today && data.today <= data.end;
      nav.replaceChildren();
      append(nav, [button("‹", () => go(data.period, shiftAnchor(data, -1)), "btn tiny"),
        h("span", { class: "range" }, rangeLabel(data)),
        data.end < data.today ? button("›", () => go(data.period, shiftAnchor(data, 1)), "btn tiny") : null,
        isNow ? null : button("Current period", () => go(data.period, null), "btn tiny")]);
    }
    return statsBody(data, choices.names, go);
  }, "stats:" + query);
}

function shiftDays(iso, days) { const d = localDay(iso); d.setDate(d.getDate() + days); return isoDate(d); }

function statsBody(data, names, go) {
  if (!data.overall.focus_seconds) {
    return h("div", { class: "welcome" }, notice("No focus history yet.", "info"),
      h("p", null, "Start a session with the ", h("a", { href: "#/focus" }, "focus timer"), " or add a past session under History."));
  }
  const k = data.kpis;
  const card = (key, [value, unit], sub, cls = "") => h("div", { class: "stat " + cls }, h("div", { class: "k" }, key),
    h("div", { class: "v" }, value, h("small", null, unit)), sub ? h("div", { class: "sub-k" }, sub) : null);
  const diff = k.focus_seconds - k.previous_seconds;
  const compare = k.previous_seconds || k.focus_seconds
    ? `${durText(Math.abs(diff))} ${diff >= 0 ? "more" : "less"} than ${PREVIOUS_NAMES[data.period]}` : null;
  const rate = k.completion_rate === null ? null : `${Math.round(k.completion_rate * 100)}% completion`;
  const parts = [h("section", { class: "stats" },
    card("Focus time", durParts(k.focus_seconds), compare),
    card("Completed focus sessions", [String(k.pomodoros), "sessions"], [rate, k.interrupted ? `${countText(k.interrupted, "interruption")}` : null].filter(Boolean).join(" · ") || null),
    data.period === "day"
      ? card("Sessions logged", [String(k.sessions), "sessions"], "Focus and stopwatch sessions")
      : card("Average daily focus", durParts(k.avg_active_day), `Average over ${countText(k.active_days, "active day")} out of ${k.days}`),
    card("Longest session", durParts(k.longest_seconds),
      data.period !== "day" && k.best_day ? `Most active day · ${shortDate(k.best_day)} · ${durText(k.best_day_seconds)}` : null))];

  const title = data.period === "day" ? "Focus by hour" : data.period === "year" ? "Focus by month" : "Focus by day";
  const few = data.buckets.length <= 7;
  const trend = columnChart(data.buckets, {
    label: (b, i) => data.period === "day" ? (i % 3 === 0 ? String(i) : "")
      : data.period === "year" ? MONTH_SHORT.format(localDay(b.key + "-01"))
      : few ? WEEKDAYS[localDay(b.key).getDay()] : (i === 0 || localDay(b.key).getDate() % 5 === 0 ? String(localDay(b.key).getDate()) : ""),
    tip: b => (data.period === "day" ? `${b.key}:00–${Number(b.key) + 1}:00` : data.period === "year" ? MONTH_YEAR.format(localDay(b.key + "-01")) : weekdayDate(b.key))
      + ` · ${b.seconds ? durText(b.seconds) : "No focus time"}` + (b.pomodoros ? ` · ${countText(b.pomodoros, "session")}` : ""),
    onPick: data.period === "day" ? null : data.period === "year" ? b => go("month", b.key + "-01") : b => go("day", b.key),
    mark: b => b.key === data.today,
  });
  parts.push(h("div", { class: "pcard chart-card" }, h("h3", null, title,
    data.period === "day" ? null : h("span", { class: "muted" }, " · Select a bar for details")), trend));

  const row = [];
  if (data.period !== "day") {
    const peak = data.hours.indexOf(Math.max(...data.hours));
    row.push(h("div", { class: "pcard chart-card" }, h("h3", null, "Focus by time of day",
      data.hours[peak] ? h("span", { class: "muted" }, ` · Peak ${peak}:00–${peak + 1}:00`) : null),
      columnChart(data.hours.map((seconds, hour) => ({ key: String(hour), seconds })), {
        label: (b, i) => i % 6 === 0 ? String(i) : "",
        tip: b => `${b.key}:00–${Number(b.key) + 1}:00 · ${b.seconds ? durText(b.seconds) : "No focus time"}` })));
  }
  row.push(h("div", { class: "pcard" }, h("h3", null, "By course"),
    data.by_course.length ? shareRows(data.by_course.map(c => ({ name: courseName(names, c.course_key, c.course), value: c.seconds,
      text: durText(c.seconds), cls: courseClass(c.course_key) }))) : h("p", { class: "muted small" }, "No focus time in this period.")));
  parts.push(h("div", { class: "chart-row" }, row));

  const interrupted = Object.entries(data.reasons).sort((a, b) => b[1] - a[1]);
  parts.push(h("div", { class: "chart-row" },
    h("div", { class: "pcard" }, h("h3", null, "Top tasks"),
      data.by_task.length ? h("ol", { class: "rank" }, data.by_task.map(t => h("li", { class: courseClass(t.course_key) },
        h("span", { class: "what" }, h("i"), t.title || "Untitled task",
          h("small", null, courseName(names, t.course_key, t.course), ` · ${countText(t.sessions, "session")}`)),
        h("b", null, durText(t.seconds))))) : h("p", { class: "muted small" }, "No focus time in this period.")),
    h("div", { class: "pcard" }, h("h3", null, "Interruption reason"),
      interrupted.length ? shareRows(interrupted.map(([reason, count]) => ({ name: REASON_NAMES[reason] || "No reason given",
        value: count, text: countText(count, "interruption"), dot: false, cls: "neutral" })))
        : h("p", { class: "muted small" }, "No sessions ended early in this period."),
      h("p", { class: "muted small" }, "Add an interruption reason when ending a session or from History."))));

  if (data.records) {
    parts.push(h("div", { class: "pcard" }, h("h3", null, "Sessions for this day"),
      data.records.length ? data.records.map(r => recordLine(r, names)) : h("p", { class: "muted small" }, "No sessions for this day.")));
  }

  const o = data.overall;
  parts.push(h("div", { class: "pcard" }, h("h3", null, "Past year"), heatmap(data, day => go("day", day)),
    h("div", { class: "overall" },
      h("div", null, h("b", null, durText(o.focus_seconds)), h("span", null, "Total focus time")),
      h("div", null, h("b", null, String(o.pomodoros)), h("span", null, "Total focus sessions")),
      h("div", null, h("b", null, countText(o.streak, "day")), h("span", null, `Focus streak · Best ${countText(o.best_streak, "day")}`)),
      h("div", null, h("b", null, countText(o.goal_streak, "day")), h("span", null, `Goal streak · Best ${countText(o.best_goal_streak, "day")}`)),
      h("div", null, h("b", null, durText(o.avg_active_day)), h("span", null, `Daily average across ${countText(o.active_days, "active day")}`)))));
  return parts;
}

// ---------------------------------------------------------------- page: focus records

let historyFilter = { start: "", end: "", course: "", q: "" };

async function historyView(body) {
  const choices = await focusCourses();
  const today = isoDate(new Date());
  const from = h("input", { type: "date", class: "field", value: historyFilter.start || shiftDays(today, -29), "aria-label": "Start date" });
  const to = h("input", { type: "date", class: "field", value: historyFilter.end || today, "aria-label": "End date" });
  const course = courseSelect(choices, historyFilter.course, "All courses");
  const q = h("input", { type: "search", class: "field", placeholder: "Search tasks or notes", value: historyFilter.q, "aria-label": "Search" });
  const list = h("div");
  const refresh = () => {
    historyFilter = { start: from.value, end: to.value, course: course.value, q: q.value.trim() };
    const params = new URLSearchParams(Object.entries(historyFilter).filter(([, v]) => v));
    load(list, async () => historyTable(await api("/focus/history?" + params), choices, refresh), "focus-history:" + params);
  };
  q.addEventListener("keydown", e => { if (e.key === "Enter") refresh(); });
  const file = h("input", { type: "file", accept: ".json,application/json", hidden: true, onchange: () => importRecords(file, refresh) });
  append(body, [h("div", { class: "toolbar filters" }, from, "–", to, course, q, button("Filter", refresh, "btn"),
    h("span", { class: "grow" }),
    button("Add session…", () => addRecord(choices, refresh), "btn"),
    button("Export backup", exportRecords, "btn ghost"),
    button("Import…", () => file.click(), "btn ghost"), file), list]);
  refresh();
}

function historyTable(result, choices, refresh) {
  if (!result.records.length) return empty("No focus history in this period.");
  return [h("p", { class: "muted small" }, `${countText(result.records.length, "session")} · ${durText(result.total_seconds)} total`,
      result.truncated ? " (Showing the latest 500. Narrow the date range to see older sessions.)" : ""),
    h("div", { class: "table-wrap" }, h("table", { class: "records" },
      h("thead", null, h("tr", null, ["Date", "Time", "Focus", "Course", "Task", "Status", ""].map(t => h("th", null, t)))),
      h("tbody", null, result.records.map(r => {
        const task = r.task || {};
        return h("tr", null,
          h("td", { class: "num" }, weekdayDate(isoDate(new Date(r.start)))),
          h("td", { class: "num" }, `${clockOf(r.start)}–${clockOf(r.end)}`),
          h("td", { class: "num" }, durText(r.focus_seconds)),
          h("td", null, h("span", { class: "course-dot " + courseClass(task.course_key) }, h("i"),
            courseName(choices.names, task.course_key, task.course))),
          h("td", null, task.title || h("span", { class: "muted" }, "—"), r.note ? h("div", { class: "muted small" }, r.note) : null),
          h("td", null, recordStatus(r)),
          h("td", { class: "actions" }, button("Edit", () => editRecord(r, choices, refresh), "btn tiny"), " ",
            button("Delete", () => deleteRecord(r, refresh), "btn tiny ghost")));
      }))))];
}

function recordFields(choices, task = {}, note = "") {
  const course = courseSelect(choices, task.course_key);
  const title = h("input", { class: "field", maxlength: "120", value: task.title || "", placeholder: "Task details (optional)" });
  const memo = h("textarea", { class: "field", maxlength: "500", rows: "2", placeholder: "Notes (optional)" });
  memo.value = note || "";
  const value = () => {
    const result = { title: title.value.trim() || null };
    if (course.value) Object.assign(result, { course_key: course.value, course: courseName(choices.names, course.value) });
    if (task.plan_task) Object.assign(result, { plan_date: task.plan_date, plan_task: task.plan_task });
    return result;
  };
  return { value, note: () => memo.value.trim() || null,
    rows: [h("label", { class: "form-row" }, "Course", course), h("label", { class: "form-row" }, "Task", title),
           h("label", { class: "form-row" }, "Notes", memo)] };
}

async function addRecord(choices, refresh) {
  const start = new Date(Date.now() - 30 * 60000);
  start.setMinutes(Math.floor(start.getMinutes() / 5) * 5);
  const when = h("input", { type: "datetime-local", class: "field", value: `${isoDate(start)}T${timeLabel(start)}` });
  const minutes = h("input", { type: "number", class: "field num-field", value: "30", step: "5", inputmode: "numeric" });
  const fields = recordFields(choices, currentTask());
  const ok = await confirmDialog("Add a past focus session", [
    h("p", { class: "muted small" }, "Manually logged sessions count toward focus time. Choose a time that is clear of other sessions."),
    h("label", { class: "form-row" }, "Start time", when), h("label", { class: "form-row" }, "Duration (min)", minutes), fields.rows], "Manual entry");
  if (!ok) return;
  try {
    await api("/focus/records", { start: when.value, minutes: Number(minutes.value), task: fields.value(), note: fields.note() });
    toast("Session added.");
    refresh();
  } catch (e) { toast(e.message, true); }
}

async function editRecord(record, choices, refresh) {
  const fields = recordFields(choices, record.task, record.note);
  const interrupted = record.kind === "pomodoro" && !record.completed;
  const reason = h("select", { class: "field" }, h("option", { value: "" }, "Skip for now"), REASONS.map(([value, text]) => h("option", { value }, text)));
  reason.value = record.reason || "";
  const ok = await confirmDialog("Edit session", [
    h("p", { class: "muted small" }, `${weekdayDate(isoDate(new Date(record.start)))} ${clockOf(record.start)}–${clockOf(record.end)}· ${durText(record.focus_seconds)} of focus. To change the time, delete this session and add a new one.`),
    fields.rows, interrupted ? h("label", { class: "form-row" }, "Interruption reason", reason) : null], "Save");
  if (!ok) return;
  const changes = { task: fields.value(), note: fields.note() };
  if (interrupted) changes.reason = reason.value || null;
  try {
    await api("/focus/records/edit", { id: record.id, changes });
    refresh();
  } catch (e) { toast(e.message, true); }
}

async function deleteRecord(record, refresh) {
  const ok = await confirmDialog("Delete this session?",
    h("p", null, `${weekdayDate(isoDate(new Date(record.start)))} ${clockOf(record.start)}· ${durText(record.focus_seconds)} of focus. Deleting removes it from your stats.`), "Delete");
  if (!ok) return;
  try {
    await api("/focus/records/delete", { id: record.id, confirm: true });
    toast("Session deleted.");
    refresh();
  } catch (e) { toast(e.message, true); }
}

async function exportRecords() {
  try {
    const data = await api("/focus/export");
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 1)], { type: "application/json" }));
    const link = document.createElement("a");
    link.setAttribute("href", url);
    link.setAttribute("download", `focus-history-backup-${isoDate(new Date())}.json`);
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    toast(`Exported ${countText(data.sessions.length, "session")} to your downloads.`);
  } catch (e) { toast(e.message, true); }
}

async function importRecords(input, refresh) {
  const chosen = input.files && input.files[0];
  input.value = "";
  if (!chosen) return;
  let data;
  try { data = JSON.parse(await chosen.text()); } catch (e) { toast("Choose a valid JSON backup file.", true); return; }
  const count = Array.isArray(data && data.sessions) ? data.sessions.length : 0;
  const ok = await confirmDialog("Import focus history?", [h("p", null, `${chosen.name} · ${countText(count, "session")}`),
    h("p", { class: "muted small" }, "The import adds new sessions and skips duplicates or overlapping entries.")], "Import");
  if (!ok) return;
  try {
    const result = await api("/focus/import", { data, confirm: true });
    const i = result.imported;
    toast(`Import complete · ${i.added} added, ${i.skipped} skipped` + (i.invalid ? `, ${i.invalid} invalid` : "") + ".");
    refresh();
  } catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- page: courses

let courseWhich = "inprogress";
function viewCourses() {
  const grid = h("div");
  const names = { inprogress: "Current", future: "Upcoming", past: "Past", all: "All" };
  const seg = h("div", { class: "seg" }, Object.entries(names).map(([key, label]) =>
    h("button", { type: "button", class: key === courseWhich ? "on" : "",
      onclick: () => { courseWhich = key; viewCourses(); } }, label)));
  show(pageHead("Courses", null, null, seg), grid);
  load(grid, async () => {
    const courses = await courseList(courseWhich);
    if (!courses.length) return empty("No courses in this view.");
    return h("div", { class: "grid" }, courses.map(course => h("div", {
      class: "card course-card", tabindex: "0", role: "link",
      onclick: () => { location.hash = "#/course/" + course.id; },
      onkeydown: e => { if (e.key === "Enter") location.hash = "#/course/" + course.id; },
    },
      h("div", { class: "title" }, course.local ? course.local.title : course.name),
      h("div", { class: "muted small" }, `ID ${course.id}`),
      h("div", null, course.local
        ? [chip(course.local.folder, "accent"), " ", course.local.artemis_id ? chip("Artemis", "ok") : null,
           " ", course.local.completed ? chip("Completed", "ok") : null]
        : chip("Missing from course map")))));
  });
}

// ---------------------------------------------------------------- page: course detail

async function viewCourse(id, tab = "content") {
  const head = h("div", null, h("h1", null, "Course " + id));
  const tabs = h("div", { class: "tabs" });
  const body = h("div");
  show(h("p", null, h("a", { href: "#/courses" }, "← All courses")), head, tabs, body);

  let course = null;
  let entry = null;
  try {
    course = await findCourse(id);
    const map = await courseMap().catch(() => null);
    entry = map ? map.entries.find(e => e.moodle_id === id) : null;
  } catch (e) { /* the tab content will show the error */ }
  head.replaceChildren(
    h("h1", null, entry ? entry.title : course ? course.name : "Course " + id),
    h("div", { class: "muted small" },
      ["ID " + id, entry && "Local folder " + entry.course_dir].filter(Boolean).join(" · "), " ",
      course ? external(course.url, "Open in Moodle ↗") : null));

  const names = { content: "Content", assignments: "Assignments" };
  if (entry && entry.artemis_id) names.artemis = "Artemis materials";
  for (const [key, label] of Object.entries(names)) {
    tabs.append(h("button", { type: "button", class: key === tab ? "on" : "",
      onclick: () => { location.hash = `#/course/${id}/${key}`; } }, label));
  }
  if (tab === "assignments") load(body, () => assignmentsView(id), `course:${id}:assignments`);
  else if (tab === "artemis" && entry && entry.artemis_id) load(body, () => artemisView(entry.artemis_id), `course:${id}:artemis`);
  else load(body, () => contentView(id), `course:${id}:content`);
}

async function contentView(id) {
  const activities = await api(`/courses/${id}/activities`);
  if (!activities.length) return empty("No visible content for this course.");
  const sections = new Map();
  for (const a of activities) {
    const key = a.section_number;
    if (!sections.has(key)) sections.set(key, { title: a.section || `Section ${key}`, items: [] });
    sections.get(key).items.push(a);
  }
  return [...sections.values()].map((section, index) => h("details", { class: "section", open: index < 3 },
    h("summary", null, section.title, " ", h("span", { class: "muted small" }, `（${section.items.length}）`)),
    section.items.map(a => activityRow(a, id))));
}

function activityRow(a, courseId) {
  if (a.type === "label") {
    return h("div", { class: "activity label" + (a.available ? "" : " off") },
      h("span", { class: "type" }, chip("Note")), h("span", { class: "name" }, a.name || "Empty note"));
  }
  const row = h("div", { class: "activity" + (a.available ? "" : " off") });
  const files = h("div", { class: "files" });
  files.hidden = true;
  const actions = [];
  if (!a.available) actions.push(chip("Unavailable", "warn"));
  else if (a.url && (a.type === "resource" || a.type === "folder")) {
    actions.push(button("Files", () => {
      files.hidden = !files.hidden;
      if (!files.hidden && !files.dataset.loaded) {
        files.dataset.loaded = "1";
        load(files, async () => {
          const list = await api("/files", { url: a.url });
          if (!list.length) return h("div", { class: "muted small" }, "No files to download.");
          return list.map(file => h("div", { class: "file" },
            h("span", { class: "fname" }, file.name),
            button("Download", () => downloadFile(file, courseId), "btn tiny")));
        });
      }
    }, "btn tiny"));
  } else if (a.url) {
    actions.push(button("Read", () => readPage(a.url, a.name, courseId), "btn tiny"));
  }
  append(row, [
    h("span", { class: "type" }, chip(typeName(a.type), a.type === "assign" ? "accent" : "")),
    h("span", { class: "name" }, a.name),
    actions,
    a.url ? external(a.url, "↗") : null,
    files,
  ]);
  return row;
}

const SUBMISSION = { submitted: ["Submitted", "ok"], draft: ["Draft", "warn"], new: ["Not submitted", "danger"], unknown: ["Unknown", ""] };
const GRADING = { graded: ["Graded", "ok"], notgraded: ["Not graded", ""], unknown: ["Unknown", ""] };

async function assignmentsView(id) {
  const rows = await api(`/courses/${id}/assignments`);
  const intro = notice("Confirm submission and grading status in Moodle. This view has been tested with sample assignments.", "warn");
  if (!rows.length) return [intro, empty("No assignments for this course.")];
  return [intro, h("div", { class: "table-wrap" }, h("table", null,
    h("thead", null, h("tr", null, ["Assignments", "Due", "Submission", "Grading", "Score", ""].map(t => h("th", null, t)))),
    h("tbody", null, rows.map(r => {
      const sub = SUBMISSION[r.submission] || SUBMISSION.unknown;
      const grade = GRADING[r.grading] || GRADING.unknown;
      const unread = !r.fetched;
      return h("tr", null,
        h("td", null, r.name, r.error ? h("div", { class: "small", style: null }, chip(r.error, "danger")) : null),
        h("td", { class: "num" }, r.due || (unread ? "—" : "")),
        h("td", null, unread ? chip(r.available ? "Unread" : "Unavailable", "warn") : chip(sub[0], sub[1])),
        h("td", null, unread ? "" : chip(grade[0], grade[1])),
        h("td", { class: "num" }, r.grade || ""),
        h("td", null, r.url && r.available ? button("Details", () => readPage(r.url, r.name, id), "btn tiny") : null));
    }))))];
}

async function artemisView(artemisId) {
  const lectures = await api(`/artemis/${artemisId}/lectures`);
  const intro = h("p", { class: "muted small" }, "Loaded from Artemis. Your first sign-in may trigger a login notification from Artemis.");
  if (!lectures.length) return [intro, empty("No visible lectures.")];
  return [intro, lectures.map(lecture => h("div", { class: "card" },
    h("div", null, h("strong", null, lecture.title), " ",
      h("span", { class: "muted small" }, dateText(lecture.start_date)),
      lecture.is_tutorial ? [" ", chip("Tutorial")] : null),
    lecture.attachments.length
      ? lecture.attachments.map(att => h("div", { class: "file" },
          h("span", { class: "fname" }, att.name, " ", h("span", { class: "muted small" }, att.filename || "")),
          att.url ? button("Download", () => downloadFile({ name: att.filename || att.name, url: att.url }, artemisId, true), "btn tiny")
                  : external(att.external_url, "External link ↗")))
      : h("div", { class: "muted small" }, "No attachments.")))];
}

// ---------------------------------------------------------------- page: Artemis exercises
// The ticks are the user's own ("I have done this"), stored locally and independent of the
// Artemis score. Repository URLs come from Artemis; this page never starts a participation.

const EXERCISE_TYPES = { programming: "Programming", quiz: "Quiz", modeling: "Modeling", text: "Text", "file-upload": "File upload" };
const EXERCISE_COUNTS = { graded: ["Graded", ""], bonus: ["Bonus", "accent"], not_graded: ["Ungraded", ""] };
const DIFFICULTY = { EASY: "Easy", MEDIUM: "Medium", HARD: "Hard" };
const exerciseView = { filter: "open", type: "programming" };

async function copyText(text, what) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`Copied ${what}.`);
  } catch (e) {
    toast("Select and copy the address manually.", true);
  }
}

function repoLine(label, url, primary) {
  return h("div", { class: "repo" + (primary ? " primary" : "") },
    h("span", { class: "repo-label" }, label),
    h("code", { class: "repo-url" }, url),
    button("Copy URL", () => copyText(url, label + " URL"), "btn tiny"),
    button("Copy clone command", () => copyText("git clone " + url, "git clone command"), "btn tiny"));
}

function exerciseRepos(ex) {
  if (ex.type !== "programming") return null;
  if (ex.repositories_error) return h("div", { class: "muted small" }, ex.repositories_error);
  const { practice, graded } = ex.repositories || {};
  const lines = [];
  if (practice) lines.push(repoLine("Practice repository", practice, true));
  else if (ex.status === "closed") {
    lines.push(h("div", { class: "muted small" }, "Open the exercise in Artemis, select Practice, then return here and select Refresh."));
  }
  if (graded) lines.push(repoLine("Graded repository", graded, !practice));
  return lines.length ? h("div", { class: "repos" }, lines) : null;
}

// Sorted by release date (start date if none). Groups are release weeks (Monday to Sunday,
// Berlin time), since one lecture's exercises come out within the same week. Titles follow
// "<kind><lesson>E<number> - name" (T = tutorial example, H = homework, P = practice,
// L = lecture quiz, two digits = lesson); a week is labelled with the lesson most of its
// exercises name, so a mistyped number (an "H01" released in week 2) still lands in its week.
// Exercises released at the same moment: T before H before P before L, then by number.
// Without any date an exercise goes last ("Release date unknown") in the server's due-date order.
const EXERCISE_KIND_ORDER = "THPL";
function exerciseCode(title) {
  const match = /^\s*([A-Za-z])(\d{1,2})E(\d{1,2})(?!\d)/i.exec(String(title || ""));
  if (!match) return null;
  return { kind: match[1].toUpperCase(), lesson: Number(match[2]), number: Number(match[3]) };
}
function exerciseReleased(ex) {
  const date = new Date(ex.release_date || ex.start_date || "");
  return isNaN(date) ? null : date;
}
function releaseWeek(date) {
  const day = berlinDate(date);
  const [y, m, d] = day.split("-").map(Number);
  const weekday = (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7;  // Monday = 0
  return new Date(Date.UTC(y, m - 1, d - weekday)).toISOString().slice(0, 10);
}
function weekLessons(exercises) {
  const counts = new Map();
  for (const ex of exercises) {
    const released = exerciseReleased(ex), code = exerciseCode(ex.title);
    if (!released || !code) continue;
    const week = releaseWeek(released);
    if (!counts.has(week)) counts.set(week, new Map());
    const tally = counts.get(week);
    tally.set(code.lesson, (tally.get(code.lesson) || 0) + 1);
  }
  const lessons = new Map();
  for (const [week, tally] of counts) {
    lessons.set(week, [...tally].sort((a, b) => b[1] - a[1] || a[0] - b[0])[0][0]);
  }
  return lessons;
}
function exerciseGroups(exercises, all = exercises) {
  const kindRank = kind => { const i = EXERCISE_KIND_ORDER.indexOf(kind); return i < 0 ? EXERCISE_KIND_ORDER.length : i; };
  const rows = exercises.map((ex, index) => ({ ex, index, released: exerciseReleased(ex), code: exerciseCode(ex.title) }));
  const dated = rows.filter(r => r.released), undated = rows.filter(r => !r.released);
  const rank = r => r.code ? [kindRank(r.code.kind), r.code.kind, r.code.number] : [EXERCISE_KIND_ORDER.length + 1, "", 0];
  dated.sort((a, b) => {
    const [ak, akind, an] = rank(a), [bk, bkind, bn] = rank(b);
    return a.released - b.released || ak - bk || akind.localeCompare(bkind) || an - bn || a.index - b.index;
  });
  const lessons = weekLessons(all);
  const groups = [];
  for (const { ex, released } of dated) {
    const week = releaseWeek(released), last = groups[groups.length - 1];
    if (last && last.week === week) last.items.push(ex);
    else groups.push({ week, lesson: lessons.has(week) ? lessons.get(week) : null, items: [ex] });
  }
  if (undated.length) groups.push({ week: null, lesson: null, items: undated.map(r => r.ex) });
  return groups;
}
function exerciseGroupTitle(group) {
  if (!group.week) return "Release date unknown";
  const last = new Date(Date.parse(group.week + "T00:00:00Z") + 6 * 86400000).toISOString().slice(0, 10);
  const span = `Released ${shortDate(group.week)}–${shortDate(last)}`;
  return group.lesson === null ? span : `Lesson ${group.lesson} · ${span}`;
}

function exerciseRow(ex, courseId, onChange) {
  const box = h("input", { type: "checkbox", class: "ex-check", "aria-label": "Mark complete " + ex.title });
  box.checked = !!ex.checked;
  const row = h("div", { class: "card ex-row" + (ex.checked ? " done" : "") });
  box.addEventListener("change", async () => {
    const done = box.checked;
    box.disabled = true;
    try {
      const result = await api("/artemis/check", { course: courseId, exercise: ex.id, done, title: ex.title });
      ex.checked = Object.prototype.hasOwnProperty.call(result.checked, String(ex.id));
      ex.checked_at = result.checked[String(ex.id)] || null;
    } catch (e) {
      toast(e.message, true);
    }
    box.checked = !!ex.checked;
    box.disabled = false;
    row.classList.toggle("done", !!ex.checked);
    onChange();
  });
  const counts = EXERCISE_COUNTS[ex.counts];
  const due = ex.due_date ? new Date(ex.due_date) : null;
  const released = exerciseReleased(ex);
  const facts = [
    released ? `Released ${dayLabel(released)} ${timeLabel(released)}` : null,
    due ? `Due ${dayLabel(due)} ${timeLabel(due)}` : "No due date",
    ex.status === "not_released" ? "Not released" : null,
    ex.score !== null && ex.score !== undefined ? `Artemis score ${ex.score}%` : null,
    ex.practice_score !== null && ex.practice_score !== undefined ? `Practice score ${ex.practice_score}%` : null,
    ex.checked && ex.checked_at ? `Checked on ${dateText(ex.checked_at)}` : null,
  ].filter(Boolean).join(" · ");
  append(row, [
    h("label", { class: "ex-box" }, box),
    h("div", { class: "ex-body" },
      h("div", { class: "ex-head" },
        h("span", { class: "ex-title" }, ex.title), " ",
        external(ex.url, "Artemis ↗")),
      h("div", { class: "ex-chips" },
        chip(EXERCISE_TYPES[ex.type] || ex.type || "Other"),
        ex.difficulty ? chip(DIFFICULTY[ex.difficulty] || ex.difficulty) : null,
        counts ? chip(counts[0], counts[1]) : null,
        (ex.categories || []).map(c => chip(c)),
        ex.status === "open" ? chip("Open", "warn") : null),
      h("div", { class: "muted small" }, facts),
      exerciseRepos(ex)),
  ]);
  return row;
}

async function artemisCourseNames() {
  try {
    const map = await courseMap();
    return new Map(map.entries.filter(e => e.artemis_id).map(e => [e.artemis_id, e.title]));
  } catch (e) { return new Map(); }
}

function viewExercises(courseId) {
  const holder = h("div");
  show(pageHead("Artemis Exercises", null,
         "Completion checks stay on this computer. Select Practice in Artemis to create a practice repository."),
       holder);
  load(holder, async () => {
    const courses = await api("/artemis/courses");
    if (!courses.length) return empty("No courses in Artemis.");
    const names = await artemisCourseNames();
    const current = courses.find(c => c.id === courseId) || courses[0];
    const tabs = h("div", { class: "tabs ex-tabs" }, courses.map(c => h("button", { type: "button", class: c.id === current.id ? "on" : "",
      onclick: () => { location.hash = "#/artemis/" + c.id; } }, names.get(c.id) || c.title)));
    let list;  // one course failing keeps the tabs to the others
    try { list = await exerciseList(current.id); } catch (e) { list = notice(e.message || String(e)); }
    return [tabs, h("div", null, list)];
  }, "artemis:" + (courseId ?? ""));
}

async function exerciseList(courseId) {
  const data = await api(`/artemis/${courseId}/exercises`);
  const all = data.exercises;
  const list = h("div");
  const summary = h("span", { class: "muted small" });
  const segment = (key, options) => h("div", { class: "seg" }, options.map(([value, label]) =>
    h("button", { type: "button", class: exerciseView[key] === value ? "on" : "",
      onclick: e => { exerciseView[key] = value; e.target.parentNode.querySelectorAll("button")
        .forEach(b => b.classList.toggle("on", b === e.target)); draw(); } }, label)));
  function draw() {
    const shown = all.filter(ex => (exerciseView.type === "all" || ex.type === exerciseView.type)
      && (exerciseView.filter === "all" || (exerciseView.filter === "open") === !ex.checked));
    const pool = all.filter(ex => exerciseView.type === "all" || ex.type === exerciseView.type);
    summary.textContent = `${pool.filter(ex => ex.checked).length} / ${pool.length} complete`;
    list.replaceChildren();
    if (!shown.length) {
      append(list, [empty(exerciseView.filter === "open" && pool.length ? "All exercises are complete." : "No exercises in this view.")]);
      return;
    }
    const onChange = () => { summary.textContent = `${pool.filter(e => e.checked).length} / ${pool.length} complete`; };
    append(list, exerciseGroups(shown, all).map(group => h("section", { class: "ex-group" },
      h("h2", { class: "ex-group-head" }, exerciseGroupTitle(group),
        h("span", { class: "muted small" }, `· ${countText(group.items.length, "exercise")}`)),
      group.items.map(ex => exerciseRow(ex, courseId, onChange)))));
  }
  draw();
  return [
    data.checks_error ? notice(data.checks_error) : null,
    h("div", { class: "toolbar" },
      segment("filter", [["open", "To do"], ["done", "Completed"], ["all", "All"]]),
      segment("type", [["programming", "Programming only"], ["all", "All types"]]),
      h("span", { class: "grow" }), summary,
      button("Refresh", () => viewExercises(courseId), "btn tiny")),
    list,
  ];
}

// ---------------------------------------------------------------- page: grades

function viewGrades() {
  const body = h("div");
  show(pageHead("Moodle Grades", "Official grades are available in TUMonline."), body);
  load(body, async () => {
    const rows = await api("/grades");
    if (!rows.length) return empty("No grades to display.");
    const titles = await titlesById();
    return h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, h("th", null, "Course"), h("th", null, "Overall grade"))),
      h("tbody", null, rows.map(r => h("tr", null,
        h("td", null, titles.get(r.course_id) || r.course_name), h("td", { class: "num" }, r.grade || h("span", { class: "muted" }, "—")))))));
  }, "grades");
}

// ---------------------------------------------------------------- page: sync

const KIND_LABELS = { new: ["New", "accent"], updated: ["Updated", "warn"], unchanged: ["Unchanged", ""],
                      removed_online: ["Removed online", ""], failed: ["Failed", "danger"], local_modified: ["Modified locally", "warn"],
                      trashed: ["Moved to trash", ""], kept_local: ["Local edits kept", "warn"], renamed: ["Renamed", ""] };
let syncRows = [];
let syncBusy = false;

async function viewSync(refresh = false) {
  const body = h("div");
  show(pageHead("Sync Center", null,
         "Preview changes before downloading. Replaced or removed files go to the trash. Your local edits are kept."),
       body);
  load(body, async () => {
    const map = await courseMap(refresh);
    if (map.error) return [notice(map.error), h("p", { class: "muted small" }, "Expected course map at " + map.map_path)];
    const previous = new Map(syncRows.map(r => [r.key, r]));
    syncRows = [];
    for (const e of map.entries) {
      if (e.moodle_id) syncRows.push({ key: "moodle:" + e.moodle_id, source: "moodle", course: e.moodle_id, entry: e,
                                       dest: e.moodle_dest, exists: e.moodle_dest_exists });
      if (e.artemis_id) syncRows.push({ key: "artemis:" + e.artemis_id, source: "artemis", course: e.artemis_id, entry: e,
                                        dest: e.artemis_dest, exists: e.artemis_dest_exists });
    }
    for (const row of syncRows) {
      const old = previous.get(row.key);
      if (old) Object.assign(row, { dest: old.dest, result: old.result, error: old.error, checked: old.checked });
      else row.checked = !row.entry.completed;
    }
    if (!syncRows.length) return empty("Add Moodle or Artemis course IDs to the course map to sync files.");
    return syncTable();
  });
}

function syncTable() {
  const table = h("tbody");
  const all = h("input", { type: "checkbox", "aria-label": "Select all", onchange: e => {
    syncRows.forEach(r => { r.checked = e.target.checked; });
    table.querySelectorAll("input[type=checkbox]").forEach(box => { box.checked = e.target.checked; });
  } });
  all.checked = syncRows.every(r => r.checked);
  for (const row of syncRows) {
    const counts = h("div", { class: "counts" });
    const detail = h("tr", { class: "sync-detail" });
    detail.hidden = true;
    const box = h("input", { type: "checkbox", "aria-label": "Select course", onchange: e => { row.checked = e.target.checked; } });
    box.checked = !!row.checked;
    const input = h("input", { class: "path-input", value: row.dest, title: row.dest, "aria-label": "Destination folder",
      onchange: e => { row.dest = e.target.value.trim(); input.title = row.dest; row.result = null; renderCounts(); } });
    // Long paths: show the end (course folder\Official\…), which is the part that differs.
    requestAnimationFrame(() => { input.scrollLeft = input.scrollWidth; });
    const renderCounts = () => {
      counts.replaceChildren();
      if (row.running) counts.append(spinner(row.running));
      else if (row.error) counts.append(chip("Error · " + row.error, "danger"));
      else if (row.result) {
        for (const [kind, [label, cls]] of Object.entries(KIND_LABELS)) {
          const n = row.result[kind] ? row.result[kind].count : 0;
          if (n || kind === "new" || kind === "updated") counts.append(chip(`${label} ${n}`, n ? cls : ""));
        }
        if (!row.result.dry_run) counts.append(chip("Synced", "ok"));
        counts.append(button(detail.hidden ? "Details" : "Hide details", () => { detail.hidden = !detail.hidden; renderCounts(); }, "btn tiny"));
        detail.replaceChildren(h("td", { colspan: "5" }, Object.entries(KIND_LABELS).map(([kind, [label]]) => {
          const files = (row.result[kind] || {}).files || [];
          return files.length ? [h("strong", null, `${label}（${files.length}）`), h("ul", null, files.map(f => h("li", null, f)))] : null;
        }), (row.result.errors || []).length
          ? [h("strong", null, "Errors"), h("ul", null, row.result.errors.map(e => h("li", null, `${e.path} · ${e.error}`)))] : null));
      } else counts.append(h("span", { class: "muted small" }, "Not previewed"));
    };
    row.render = renderCounts;
    renderCounts();
    table.append(h("tr", { class: "sync-row" },
      h("td", null, box),
      h("td", null, h("div", null, row.entry.folder), h("div", { class: "muted small" }, row.entry.title),
        chip(row.source === "moodle" ? "Moodle " + row.course : "Artemis " + row.course, row.source === "moodle" ? "accent" : "ok"),
        row.entry.completed ? [" ", chip("Completed")] : null),
      h("td", null, input, h("div", { class: "small " + (row.exists ? "muted" : "") }, row.exists ? "Folder exists" : "Created on first sync")),
      h("td", null, counts),
      h("td", null, button("Preview", () => runSync([row], true), "btn tiny"), " ",
        button("Open folder", () => openFolder(row.dest), "btn tiny"))), detail);
  }
  return [
    h("div", { class: "toolbar" },
      button("Preview selected", () => runSync(syncRows.filter(r => r.checked), true), "btn"),
      button("Sync selected…", () => confirmSync(syncRows.filter(r => r.checked)), "btn primary"),
      h("span", { class: "grow" }),
      button("Reload course map", () => viewSync(true), "btn ghost")),
    h("div", { class: "table-wrap" }, h("table", null,
      h("thead", null, h("tr", null, h("th", null, all), h("th", null, "Course"), h("th", null, "Destination folder"),
        h("th", null, "Result"), h("th", null, ""))),
      table)),
  ];
}

async function runSync(rows, dryRun) {
  if (syncBusy) { toast("A sync is in progress. Wait for it to finish.", true); return; }
  if (!rows.length) { toast("Select at least one course.", true); return; }
  syncBusy = true;
  document.querySelectorAll("#main .toolbar .btn").forEach(b => { b.disabled = true; });
  try {
    for (const row of rows) {
      row.running = dryRun ? "Previewing…" : "Syncing…";
      row.error = null;
      row.render();
      statusText = `${dryRun ? "Previewing" : "Syncing"} ${row.entry.title} (${row.source === "moodle" ? "Moodle" : "Artemis"})`;
      try {
        row.result = await api("/sync", { source: row.source, course: row.course, dest_dir: row.dest,
                                          dry_run: dryRun, confirm: !dryRun });
        if (!dryRun) row.exists = true;
      } catch (e) {
        row.result = null;
        row.error = e.message;
      }
      row.running = null;
      row.render();
    }
  } finally {
    statusText = "";
    syncBusy = false;
    document.querySelectorAll("#main .toolbar .btn").forEach(b => { b.disabled = false; });
  }
  const failed = rows.filter(r => r.error || (r.result && r.result.failed && r.result.failed.count)).length;
  toast(failed ? `${dryRun ? "Preview" : "Sync"} complete. Check the results for ${countText(failed, "error")}.` : `${dryRun ? "Preview" : "Sync"} complete.`, failed > 0);
}

async function confirmSync(rows) {
  if (!rows.length) { toast("Select at least one course.", true); return; }
  const items = rows.map(r => {
    const res = r.result && r.result.dry_run ? r.result : null;
    const summary = res ? `${res.new.count} new, ${res.updated.count} updated` : "Not previewed";
      return h("li", null, `${r.entry.title} (${r.source === "moodle" ? "Moodle" : "Artemis"}) · ${summary}`,
      h("div", { class: "muted small" }, "→ " + r.dest));
  });
  const previewed = rows.filter(r => r.result && r.result.dry_run);
  const files = previewed.reduce((sum, r) => sum + r.result.new.count + r.result.updated.count, 0);
  const unknown = rows.length - previewed.length;
  const summary = unknown
    ? `${countText(rows.length, "course source")} selected. ${unknown} still need a preview. Sync downloads new and updated files.`
    : files
      ? `${countText(rows.length, "course source")} selected. Sync will download ${countText(files, "new or updated file")}.`
      : `The preview found no new files for the selected sources.`;
  const ok = await confirmDialog("Start sync?",
    [h("p", null, summary), h("ul", null, items),
     h("p", { class: "muted small" }, "You can recover replaced or removed files from the system trash. Locally edited copies are kept.")], "Start sync");
  if (ok) runSync(rows, false);
}

async function openFolder(path) {
  try { await api("/open-folder", { path }); }
  catch (e) { toast(e.message, true); }
}

// ---------------------------------------------------------------- page: course board (home)
// Per course: dates, lectures and exercises. The board only lists what exists; the user ticks
// what they have done and decides what to do first. Local files only: opening it never logs in.

const BOARD_FILTER_KEY = "board-filter";
const BOARD_OPEN_KEY = "board-open:";
const BOARD_KINDS = { assignment: "Assignment", quiz: "Quiz", project: "Project", exam: "Exam or test", registration: "Registration",
  withdrawal: "Withdrawal", schedule: "Schedule", notice: "Notice" };
const BOARD_OTHER_GROUPS = { Exams: "Past exams", Other: "Other", Slides: "Lecture attachments", Exercises: "Exercise attachments" };
function boardStored(key, fallback) {
  try { const value = localStorage.getItem(key); return value === null ? fallback : value; } catch (e) { return fallback; }
}
function boardStore(key, value) { try { localStorage.setItem(key, value); } catch (e) { /* this page only */ } }

const BOARD_COPY_KEY = "board-cache";
function viewBoard() {
  viewWithCopy(BOARD_COPY_KEY, "/board", boardPage, "course board");
}

function boardWhen(value) {
  const date = new Date(value);
  if (isNaN(date)) return String(value || "");
  return `${DAY_WITH_DATE.format(date)} · ${timeLabel(date)}`;
}

function boardTotals(courses) {
  let done = 0, total = 0;
  for (const c of courses) {
    done += (c.stats?.slides?.done || 0) + (c.stats?.exercises?.done || 0);
    total += (c.stats?.slides?.total || 0) + (c.stats?.exercises?.total || 0);
  }
  return { done, total, pct: total ? Math.round(done / total * 100) : 0 };
}

function boardPage(data) {
  let filter = boardStored(BOARD_FILTER_KEY, "open");
  if (!["open", "review", "new", "all"].includes(filter)) filter = "open";
  const list = h("div", { class: "board-courses" });
  const heroPct = h("div", { class: "hero-pct" });
  const heroSub = h("div", { class: "hero-sub" });
  const heroFill = h("i");
  const hero = h("section", { class: "board-hero", "aria-label": "Course overview" },
    h("div", { class: "board-hero-copy" },
      h("div", { class: "hero-kicker" },
        h("span", { class: "hero-tag" }, `${countText(data.courses.length, "active course")}`)),
      h("div", { class: "hero-title-row" },
        h("h1", null, "Course Board"),
        h("details", { class: "help-pop" }, h("summary", null, "Details"),
          h("p", null, "Mark work as complete as you go. Progress stays on this computer."))),
      h("p", { class: "hero-lead" }, "Track slides, exercises, and upcoming assessments by course.")),
    h("div", { class: "hero-meter" },
      h("div", { class: "hero-meter-top" }, heroPct, h("span", { class: "hero-pct-lbl" }, "Overall progress")),
      h("div", { class: "hero-bar" }, heroFill),
      heroSub));

  const seg = h("div", { class: "seg", role: "group", "aria-label": "Filter course items" },
    [["open", "To do"], ["review", "Needs review"], ["new", "New this week"], ["all", "All"]].map(([value, label]) =>
      h("button", { type: "button", class: value === filter ? "on" : "", "aria-pressed": String(value === filter),
        onclick: e => {
          filter = value;
          boardStore(BOARD_FILTER_KEY, value);
          seg.querySelectorAll("button").forEach(b => {
            b.classList.toggle("on", b === e.currentTarget);
            b.setAttribute("aria-pressed", String(b === e.currentTarget));
          });
          draw();
        } }, label)));
  function draw() {
    const totals = boardTotals(data.courses);
    heroPct.textContent = `${totals.pct}%`;
    heroSub.textContent = totals.total ? `${totals.done} / ${totals.total} slides and exercises done` : "Sync slides and exercises to track progress";
    heroFill.style.width = `${totals.pct}%`;
    list.replaceChildren(...data.courses.map(course => boardCourse(course, filter, marked)));
  }
  // Marks change data in place; the kept copy follows, so coming back shows them at once.
  function marked() { draw(); copyWrite(BOARD_COPY_KEY, data); }
  const setAll = open => { data.courses.forEach(c => boardStore(BOARD_OPEN_KEY + c.course_key, open ? "1" : "0")); draw(); };
  draw();
  const main = h("div", { class: "board-main-col" },
    h("div", { class: "toolbar" }, seg, h("span", { class: "grow" }),
      button("Expand all", () => setAll(true), "btn tiny"), button("Collapse all", () => setAll(false), "btn tiny")),
    data.courses.length ? list : empty("No active courses in the course map."));
  // The side column only holds the missed-date check; without
  // candidates the course list takes the whole width.
  const missing = boardMissing(data, () => stage.replaceWith(main));
  const stage = missing ? h("div", { class: "board-stage" }, main,
    h("aside", { class: "board-radar", "aria-label": "Dates to check" }, missing)) : main;
  return [hero, data.warnings.map(text => notice(text, "info")), stage];
}

// Dates mentioned in course pages or staff posts but missing from the check record.
function boardMissing(data, emptied) {
  const candidates = data.possibly_missing || [];
  if (!candidates.length) return null;
  const card = h("section", { class: "card board-missing" });
  const count = h("span", { class: "muted small" });
  const list = h("div");
  const draw = () => {
    count.textContent = `· ${countText(candidates.length, "date")}`;
    list.replaceChildren(...candidates.map(c => {
      const day = localDay(c.date);
      const when = c.week_of ? `Week of ${SHORT_DATE.format(day)}` : DAY_WITH_DATE.format(day);
      const ignore = button("Dismiss date", async () => {
        const ok = await confirmDialog("Dismiss this date?", [h("p", null, `${c.course} · ${when}`),
          h("p", { class: "muted small" }, c.sources[0].text),
          h("p", { class: "muted small" }, "Dismissed dates are hidden from this list.")], "Dismiss date");
        if (!ok) return;
        ignore.disabled = true;
        try {
          await api("/board/dismiss", { id: c.id });
          candidates.splice(candidates.indexOf(c), 1);
          copyWrite(BOARD_COPY_KEY, data);
          if (candidates.length) draw(); else emptied();
        } catch (e) { ignore.disabled = false; toast(e.message, true); }
      }, "btn tiny");
      return h("div", { class: "board-date board-miss " + courseClass(c.course_key) },
        h("span", { class: "when" }, when),
        h("span", { class: "course" }, c.course),
        h("span", { class: "what" }, c.sources.map((s, i) => h("div", { class: i ? "muted small" : null }, s.text, " ",
          s.url ? external(s.url, "Source") : null))),
        h("span", { class: "left" }, ignore));
    }));
  };
  draw();
  append(card, [
    h("div", { class: "board-miss-head" },
      h("h2", null, "Dates to check", count),
      h("details", { class: "help-pop" }, h("summary", null, "Details"),
        h("p", null, "These dates appear in course pages or announcements. Review the source and dismiss dates unrelated to assessments."))),
    list]);
  return card;
}

// Dates can have an exact time, a day, a week, or no known date.
function boardItemWhen(item) {
  if (item.undated) return "Date to be confirmed";
  if (item.date_only) {
    const day = localDay(item.date_only);
    if (item.week_of) return `Week of ${SHORT_DATE.format(day)}`;
    return `${DAY_WITH_DATE.format(day)} · Time to be confirmed`;
  }
  return boardWhen(item.due_at);
}
function boardItemLeft(item) {
  if (item.undated) return "";
  if (item.date_only) {
    const days = daysBetween(berlinDate(), item.date_only);
    if (item.week_of) return days <= 0 ? "This week" : `${countText(days, "day")} left`;
    return days <= 0 ? "Today" : days === 1 ? "Tomorrow" : `${countText(days, "day")} left`;
  }
  return remaining(new Date(item.due_at));
}

function boardDate(item) {
  const finished = item.completed === true || item.done === true;
  const soon = !finished && !item.undated && (item.date_only
    ? daysBetween(berlinDate(), item.date_only) <= 1 : new Date(item.due_at) - new Date() < 48 * 3600000);
  const vague = (item.date_only || item.undated) && item.raw_due;
  return h("div", { class: "board-date " + courseClass(item.course_key) + " bare" + (finished ? " done" : "") + (soon ? " soon" : "") },
    h("span", { class: "when" }, boardItemWhen(item)),
    h("span", { class: "what" }, external(item.url, item.title) || item.title,
      BOARD_KINDS[item.kind] ? chip(BOARD_KINDS[item.kind]) : null,
      (item.conflict || []).length > 1 ? chip("Conflicting dates", "warn") : null,
      vague ? h("span", { class: "muted small" }, " " + item.raw_due.replace(/^\s*\d{4}-\d{2}-\d{2}\s*(?:那周)?\s*/, "")) : null),
    h("span", { class: "left" }, finished ? "Complete" : boardItemLeft(item)),
    item.details ? h("details", { class: "board-note" }, h("summary", null, "Details"), h("p", null, item.details)) : null);
}

function boardCourse(course, filter, redraw) {
  const key = BOARD_OPEN_KEY + course.course_key;
  const shown = row => filter === "all" ? true : filter === "open" ? !row.done
    : filter === "review" ? (row.points || []).some(p => p.state === "fuzzy" || p.state === "unknown") : row.new;
  const next = course.dates.find(d => d.completed !== true && d.done !== true && !d.undated);
  const { slides, exercises } = course.stats;
  const courseDone = slides.done + exercises.done;
  const courseTotal = slides.total + exercises.total;
  const coursePct = courseTotal ? Math.round(courseDone / courseTotal * 100) : 0;
  const miniFill = h("i");
  miniFill.style.width = `${coursePct}%`;
  const changed = () => {
    course.stats.slides.done = course.slides.filter(r => r.done).length;
    course.stats.exercises.done = course.exercises.filter(r => r.done).length;
    course.stats.new = [...course.slides, ...course.exercises].filter(r => r.new).length;
    const counts = { known: 0, fuzzy: 0, unknown: 0, unmarked: 0, total: 0 };
    for (const r of course.slides) for (const p of r.points || []) { counts[p.state || "unmarked"]++; counts.total++; }
    course.stats.points = counts;
    redraw();
  };
  const section = (title, rows, all, none) => h("section", { class: "board-section" }, h("h3", null, title),
    !all.length ? h("div", { class: "empty" }, none)
      : rows.length ? rows.map(row => boardRow(row, filter, changed))
        : h("div", { class: "empty" }, filter === "new" ? "Nothing new this week."
          : filter === "review" ? "No concepts marked for review." : "All items are complete."));
  const groups = {};
  for (const file of course.other) (groups[file.group] = groups[file.group] || []).push(file);
  const details = h("details", { class: "board-course " + courseClass(course.course_key), open: boardStored(key, "0") === "1" || null },
    h("summary", null,
      h("span", { class: "board-head-main" },
        h("span", { class: "board-name" }, course.name),
        course.stats.new ? chip(`${course.stats.new} new`, "accent") : null),
      h("span", { class: "board-metrics" },
        h("span", { class: "board-metric" }, "Slides ", h("b", null, `${slides.done}/${slides.total}`)),
        h("span", { class: "board-metric" }, "Exercises ", h("b", null, `${exercises.done}/${exercises.total}`)),
        course.stats.points && course.stats.points.total
          ? h("span", { class: "board-metric" }, "Concepts ", h("b", null, boardPointSummary(course.stats.points))) : null,
        h("span", { class: "mini-bar", title: `${courseDone} / ${courseTotal} complete (${coursePct}%)` }, miniFill)),
      next ? h("span", { class: "board-next" }, `Next · ${boardItemWhen(next)} ${next.title} (${boardItemLeft(next)})`) : null),
    h("div", { class: "board-body" },
      course.dates.length ? h("section", { class: "board-section" }, h("h3", null, "Dates"), course.dates.map(d => boardDate(d))) : null,
      h("div", { class: "board-split" },
        section("Slides", course.slides.filter(shown), course.slides, "No slides synced yet."),
        section("Exercises", course.exercises.filter(shown), course.exercises, "No exercises synced yet.")),
      course.other.length ? h("details", { class: "board-other" }, h("summary", null, `Other materials (${countText(course.other.length, "file")})`),
        Object.entries(groups).map(([group, files]) => [
          h("h3", null, BOARD_OTHER_GROUPS[group] || group),
          h("ul", null, files.map(f => h("li", null, f.name, f.pages ? `· ${countText(f.pages, "page")}` : "")))]),
        !VIA_TAILNET && course.other[0] ? button("Show in folder", () => openFolder(course.other[0].folder), "btn tiny") : null) : null));
  details.addEventListener("toggle", () => boardStore(key, details.open ? "1" : "0"));
  return details;
}

function boardRow(row, filter, changed) {
  const toggle = h("button", { type: "button", class: "mark" + (row.done ? " on" : ""), "aria-pressed": String(row.done),
    title: row.done ? "Mark as incomplete" : "Mark as complete" }, row.done ? "Done" : "To do");
  toggle.addEventListener("click", async () => {
    toggle.disabled = true;
    try {
      const result = await api("/board/mark", { item: row.id, done: !row.done });
      row.done = result.done;
      row.done_at = result.at;
      if (row.done) { row.new = false; row.changed_since_done = false; }
      if (row.done && filter === "open") toast(`Marked ${row.label} as done. Use All to undo.`);
      changed();
    } catch (e) { toggle.disabled = false; toast(e.message, true); }
  });
  const files = row.files || [];
  const head = row.kind === "artemis"
    ? [h("b", null, external(row.url, row.label) || row.label), chip("Artemis"),
       row.due_at ? h("span", { class: "muted small" }, "Due " + boardWhen(row.due_at)) : null]
    : [h("b", null, row.label), row.number !== null && files[0] ? h("span", { class: "muted small" }, files.length > 1 ? countText(files.length, "file") : "") : null];
  const folder = files.find(f => !f.missing);
  return h("div", { class: "board-row" + (row.done ? " done" : "") }, toggle,
    h("div", { class: "board-main" },
      h("div", { class: "board-title" }, head,
        row.new ? chip("New", "accent") : null,
        row.changed_since_done ? chip("Updated since completion", "warn") : null),
      row.kind === "artemis" && row.details ? h("div", { class: "board-files" }, row.details) : null,
      files.length ? h("div", { class: "board-files" }, files.map(f => h("div", null,
        h("span", null, f.name), f.pages ? h("span", null, countText(f.pages, "page")) : null,
        f.new && !row.done && files.length > 1 ? h("span", null, "New") : null,
        f.missing ? h("span", null, "File missing locally") : null))) : null,
      row.kind === "slides" ? boardPoints(row, changed) : null),
    folder && !VIA_TAILNET ? button("Open folder", () => openFolder(folder.folder), "btn tiny") : null);
}

// Knowledge points of one lecture: 2–4 big topics, collapsed by default; the user marks each one.
const POINT_STATES = [["known", "Know it"], ["fuzzy", "Unsure"], ["unknown", "Need review"]];
function boardPointSummary(counts) {
  const parts = [["known", "Know it"], ["fuzzy", "Unsure"], ["unknown", "Need review"], ["unmarked", "Unmarked"]]
    .filter(([key]) => counts[key]).map(([key, label]) => `${label} ${counts[key]}`);
  return parts.join(" ");
}
async function practicePoint(point) {
  try {
    const attempt = await api("/practice/start", { point: point.id });
    const answerBox = h("textarea", { class: "field", rows: 4, "aria-label": "Your answer" });
    const prior = attempt.profile.attempts ? h("p", { class: "muted" },
      "Last assessment · " + Math.round(attempt.profile.mastery * 100) + "% · " + countText(attempt.profile.attempts, "self-assessment")) : null;
    if (!await confirmDialog(attempt.title, [prior, h("p", null, attempt.prompt), answerBox], "Show reference answer")) return;
    const result = await api("/practice/reveal", { id: attempt.id });
    const selection = h("select", { class: "field", "aria-label": "Self-assessment" },
      h("option", { value: "" }, "Choose your result"),
      h("option", { value: "correct" }, "Correct"),
      h("option", { value: "review" }, "Needs review"));
    const submitted = await confirmDialog("Check your answer",
      [h("p", null, result.answer), answerBox.value ? h("p", { class: "muted" }, "Your answer · " + answerBox.value) : null,
        selection], "Save assessment");
    if (!submitted || !selection.value) return;
    const profile = await api("/practice/submit", { id: attempt.id, correct: selection.value === "correct" });
    await confirmDialog("Learning profile", [h("p", null, "Estimated mastery " + Math.round(profile.mastery * 100) + "%"),
      h("p", { class: "muted" }, countText(profile.attempts, "self-assessment") + " · Review this concept in the original slides."),
      profile.ability === null ? null : h("p", { class: "muted" }, "Estimated course ability " + profile.ability.toFixed(2)),
      button("Find review materials", () => {
        $("#dialog").close();
        location.hash = "#/retrieval/" + encodeURIComponent(attempt.course) + "/" + encodeURIComponent(attempt.title);
      }, "btn ghost")], "Done");
  } catch (e) { toast(e.message, true); }
}

function boardPoints(row, changed) {
  if (row.points === null) return h("div", { class: "board-points-todo muted small" }, "Concepts are still being prepared");
  if (!row.points.length) return null;
  const key = "board-points-open:" + row.id;
  const counts = { known: 0, fuzzy: 0, unknown: 0, unmarked: 0 };
  for (const p of row.points) counts[p.state || "unmarked"]++;
  const box = h("details", { class: "board-points", open: boardStored(key, "0") === "1" || null },
    h("summary", null, `${countText(row.points.length, "concept")} · `, boardPointSummary(counts),
      row.points_stale ? chip("Slides changed. Concepts need review.", "warn") : null),
    row.points.map(point => {
      const buttons = POINT_STATES.map(([state, label]) => {
        const on = point.state === state;
        const b = h("button", { type: "button", class: "pt-" + state + (on ? " on" : ""), "aria-pressed": String(on),
          title: on ? "Clear this rating" : `Mark as ${label}` }, label);
        b.addEventListener("click", async () => {
          b.disabled = true;
          try {
            const result = await api("/board/point", { point: point.id, state: on ? null : state });
            point.state = result.state;
            point.state_at = result.at;
            changed();
          } catch (e) { b.disabled = false; toast(e.message, true); }
        });
        return b;
      });
      const pages = point.pages ? `p.${point.pages[0]}${point.pages[1] !== point.pages[0] ? "–" + point.pages[1] : ""}` : "";
      return h("div", { class: "board-point" },
        h("div", { class: "pt-text" }, h("span", null, point.title), pages ? h("span", { class: "muted small" }, " " + pages) : null,
          point.detail ? h("div", { class: "muted small" }, point.detail) : null),
        h("div", { class: "pt-marks", role: "group", "aria-label": `Rate your understanding of ${point.title}` }, buttons,
          button("Practice", () => practicePoint(point), "btn ghost tiny")));
    }));
  box.addEventListener("toggle", () => boardStore(key, box.open ? "1" : "0"));
  return box;
}

const TUMONLINE_PORTAL = "https://campus.tum.de/tumonline/ee/ui/ca2/app/desktop/#/home?$ctx=lang=EN";

function tumonlineTable(columns, rows) {
  if (!rows.length) return empty("No records found.");
  return h("div", { class: "table-wrap" }, h("table", null,
    h("thead", null, h("tr", null, columns.map(label => h("th", { scope: "col" }, label)))),
    h("tbody", null, rows.map(row => h("tr", null, row.map(value => h("td", null, value ?? "—")))))));
}

function viewTumonline(section) {
  const tabs = [["calendar", "Timetable and exams"], ["courses", "My courses"], ["grades", "Official grades"]];
  const active = tabs.some(([key]) => key === section) ? section : "calendar";
  const body = h("div", null);
  const navigation = h("nav", { class: "tabs", "aria-label": "TUMonline data" },
    tabs.map(([key, label]) => h("a", {
      href: "#/tumonline/" + key, class: key === active ? "on" : null,
      "aria-current": key === active ? "page" : null,
    }, label)));
  const instructions = h("details", { class: "card" }, h("summary", null, "Connect to TUMonline"),
    h("ol", null,
      h("li", null, "Run in the project terminal ", h("code", null, "python -I -B tum_moodle_auto.py setup-tumonline"), "."),
      h("li", null, "Sign in to TUMonline and activate TUM Study Helper under Token Management in your profile menu."),
      h("li", null, "Grant the calendar, courses, or grades permissions you need, then select Refresh here.")));
  show(pageHead("TUMonline", "View the timetable, courses, and grades that you have authorized.", null,
    external(TUMONLINE_PORTAL, "Open TUMonline")), navigation, instructions,
    button("Refresh", refresh), body);

  async function refresh() {
    await load(body, async () => {
      const data = await api("/tumonline/" + active);
      if (active === "calendar") {
        const rows = data.events.map(event => [
          event.start, event.end, external(event.url, event.title || "Open course") || event.title,
          event.cancelled ? "Cancelled" : event.exam ? "Exam" : event.appointment_type,
          event.locations?.join(" · ") || null,
        ]);
        return [h("p", { class: "muted small" }, "Berlin time. Shows available events from the past 7 days through the next 120 days."),
          tumonlineTable(["Starts", "Ends", "Event", "Type", "Location"], rows)];
      }
      if (active === "courses") return tumonlineTable(["Course code", "Course", "Semester", "Type"],
        data.map(course => [course.course_number, course.title, course.semester, course.type]));
      return tumonlineTable(["Date", "Course", "Grade", "ECTS"],
        data.map(grade => [grade.date, grade.title, grade.grade, grade.credits]));
    });
  }
  refresh();
}

function dateReviewCards(items, onSaved) {
  const displayed = new Set();
  const preferred = [...items].sort((a, b) => Number(b.source.startsWith("moodle:")) - Number(a.source.startsWith("moodle:")));
  return preferred.flatMap(item => {
    const conflict = item.source_date_review;
    if (conflict && displayed.has(conflict.id)) {
      return item.date_review ? [dateReviewCard(item, null, onSaved)] : [];
    }
    if (conflict) displayed.add(conflict.id);
    return [dateReviewCard(item, conflict, onSaved)];
  });
}

async function viewDateReview(week) {
  const body = h("div", { class: "panel" }, "Loading dates…");
  const planLink = "#/smart-plan" + (/^\d{4}-\d{2}-\d{2}$/.test(week || "") ? "/" + week : "");
  show(pageHead("Date Review", "Resolve ambiguous dates and choose which source deadline Smart Plan should use.", null,
    h("a", { class: "btn", href: planLink }, "Back to Smart Plan")), body);
  let signature = null;
  async function refresh() {
    try {
      if (!body.isConnected) return;
      if (body.contains(document.activeElement) && document.activeElement.matches("select")) return;
      const { items, sources } = await api("/date-review");
      if (!body.isConnected || (body.contains(document.activeElement) && document.activeElement.matches("select"))) return;
      const next = JSON.stringify({ items, sources });
      if (next === signature) return;
      signature = next;
      const sourceStatus = (sources || []).map(source => h("p", { class: "muted small" },
        source.name + " · " + (source.ok ? "Last checked " + boardWhen(source.checked_at)
          : "Latest check failed" + (source.last_success ? " · Last success " + boardWhen(source.last_success) : ""))));
      const cards = dateReviewCards(items, () => {
        if (!body.isConnected) return;
        viewDateReview(week);
        $("#main").focus();
      });
      body.replaceChildren(...sourceStatus, ...(cards.length ? cards
        : [empty("No imported email dates or deadlines to review.")]));
    } catch (error) {
      if (!signature) body.replaceChildren(notice(error.message));
    } finally {
      if (body.isConnected) setTimeout(refresh, 30000);
    }
  }
  await refresh();
}

const sourceDeadlineFormat = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Europe/Berlin", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

function sourceDeadline(candidate) {
  return candidate.at ? sourceDeadlineFormat.format(new Date(candidate.at)) + "· Berlin time"
    : candidate.date + " (no time specified)";
}

function sourceDateConflict(review, onSaved) {
  const panel = h("section", { class: "board-section" }, h("h4", null, "Confirm deadline"));
  const label = { moodle: "Moodle", gmail: "Gmail", outlook: "Outlook", artemis: "Artemis", tumonline: "TUMonline" };
  const names = candidate => [...new Set(candidate.observations.map(row => {
    const key = row.source.split(":", 1)[0];
    return label[key] || key;
  }))].join(" / ");
  const sources = h("ul", null, review.candidates.map(candidate => h("li", null,
    h("strong", null, sourceDeadline(candidate)), " · ", names(candidate),
    h("ul", null, candidate.observations.map(row =>
      h("li", { class: "muted small" }, external(row.url, row.title) || row.title, " · ", row.raw))))));
  const controls = h("div");
  panel.append(sources, controls);

  function render(editing) {
    const saved = review.confirmation;
    if (saved && !editing) {
      controls.replaceChildren(h("p", { role: "status" }, "Confirmed · " + sourceDeadline(saved)),
        button("Change deadline", () => render(true)));
      return;
    }
    const select = h("select", null, h("option", { value: "" }, "Select a date and time"),
      review.candidates.map(candidate => h("option", { value: candidate.id },
        sourceDeadline(candidate) + " · " + names(candidate))));
    select.value = saved?.candidate_id || "";
    const status = h("p", { role: "status", class: "small" });
    const cancel = saved ? button("Cancel", () => render(false)) : null;
    const save = button(saved ? "Save deadline" : "Confirm deadline", async () => {
      save.disabled = select.disabled = true;
      if (cancel) cancel.disabled = true;
      try {
        review.confirmation = await api("/date-review/confirm-source", {
          id: review.id, candidate_id: select.value, revision: saved?.revision || 0, confirm: true,
        });
        onSaved();
      } catch (error) {
        status.textContent = error.message;
        save.disabled = select.disabled = false;
        if (cancel) cancel.disabled = false;
      }
    }, "btn primary");
    save.disabled = !select.value;
    select.addEventListener("change", () => { save.disabled = !select.value; });
    controls.replaceChildren(h("label", null, "Deadline to use ", select), " ", save,
      ...(cancel ? [" ", cancel] : []), status);
    if (saved) select.focus();
  }
  render(false);
  return panel;
}

function dateReviewCard(item, conflict, onSaved) {
  const review = item.date_review;
  const sourceLabels = { gmail: "Gmail message", outlook: "Outlook message" };
  const sourceName = sourceLabels[item.source.split(":", 1)[0]] || item.source;
  const source = external(item.url, sourceName) || sourceName;
  const due = item.times.due;
  const match = item.moodle_match;
  const status = h("p", { class: "small", role: "status" });
  const actions = h("div");
  const card = h("section", { class: "board-section" },
    h("h3", null, item.title),
    h("p", { class: "muted small" }, item.course || item.course_key || "Course to be confirmed", " · ", source),
    h("p", null, "Original deadline ", h("code", null, item.times.due.raw)),
    match && !conflict ? h("p", { class: "small" }, external(match.url, "Possible Moodle match"), " · ", boardWhen(match.due_at),
      match.different ? chip("Differs from the email date", "warn") : null) : null,
    status, actions, conflict ? sourceDateConflict(conflict, onSaved) : null);
  if (!review) {
    status.textContent = item.due_at ? "Normalized deadline · " + boardWhen(item.due_at)
      : due.date ? "Normalized date · " + due.date : "Time needs review";
    return card;
  }

  function render(editing = !review.confirmation) {
    const saved = review.confirmation;
    status.textContent = saved ? "Confirmed date · " + saved.date
      : review.reason === "year_inferred" ? "Review needed · Year inferred from the email date" : "Review needed";
    if (!editing) {
      actions.replaceChildren(button("Change date", () => render(true)));
      return;
    }
    const select = h("select", null, h("option", { value: "" }, "Select a date"),
      review.candidates.map((date, index) =>
        h("option", { value: date }, date + (review.candidates.length === 1 ? "" : index === 0 ? " (day/month/year)" : " (month/day/year)"))));
    select.value = saved?.date || "";
    const cancel = saved ? button("Cancel", () => render(false)) : null;
    const confirm = button(saved ? "Save changes" : "Confirm date", async () => {
      confirm.disabled = select.disabled = true;
      if (cancel) cancel.disabled = true;
      try {
        review.confirmation = await api("/date-review/confirm", {
          id: review.id, date: select.value, revision: saved?.revision || 0, confirm: true,
        });
        onSaved();
      } catch (error) {
        status.textContent = error.message;
        confirm.disabled = select.disabled = false;
        if (cancel) cancel.disabled = false;
      }
    }, "btn primary");
    confirm.disabled = !select.value;
    select.addEventListener("change", () => { confirm.disabled = !select.value; });
    actions.replaceChildren(h("label", null, "Date interpretation ", select), " ", confirm, ...(cancel ? [" ", cancel] : []));
    if (saved) select.focus();
  }

  render();
  return card;
}

// ---------------------------------------------------------------- page: smart plan

// The intelligent layer (planner_core) reports these codes; keep the labels short here.
const SP_RULES = {
  C2_IMPLAUSIBLE_TIME: "Unlikely time",
  C3_PAST_DUE: "Overdue",
  C4_DUPLICATE_UNMERGED: "Possible duplicate",
  C5_TIME_OVERLAP: "Time overlap",
  C6_DEADLINE_LATE: "After deadline",
  C7_DAILY_OVERLOAD: "Daily limit exceeded",
  C8_COMMUTE_GAP: "Insufficient travel time",
  C9_CAPACITY_DEFICIT: "Insufficient time",
  C10_HIGH_PRIORITY_DROPPED: "High-priority task omitted",
  C11_OUTSIDE_WAKING: "Outside waking hours",
  C12_COMMITMENT_OVERLAP: "Timetable overlap"
};
const SP_DROP = {
  DEADLINE_PASSED: "Deadline passed",
  DEADLINE_TOO_OLD: "Deadline too far in the past",
  TASK_TOO_LONG: "Task too long",
  CAPACITY_DEFICIT: "Weekly capacity exceeded",
  NO_FREE_SLOT: "No suitable time slot"
};

function spIso(day) {
  return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")}`;
}
function spDate(iso) {
  const day = new Date(iso + "T00:00:00");
  return isNaN(day) ? null : day;
}
function spShiftWeek(week, delta) {
  const day = spDate(week) || new Date();
  day.setDate(day.getDate() + delta * 7);
  return spIso(day);
}
function spHours(minutes) {
  return (Math.round((Number(minutes) || 0) / 6) / 10) + " h";
}
function spMeter(value) {
  const fill = h("i");
  fill.style.width = Math.round(Math.max(0, Math.min(1, Number(value) || 0)) * 100) + "%";
  return h("div", { class: "bar" }, fill);
}

async function viewSmartPlan(arg) {
  const week = /^\d{4}-\d{2}-\d{2}$/.test(arg || "") ? arg : null;
  const body = h("div", { class: "sp-host" });
  show(pageHead("Smart Plan", "Build a weekly plan from coursework, progress, and scheduling constraints.",
       "The preview runs locally. Scheduling uses CP-SAT when OR-Tools is available and a Python solver otherwise.",
       h("a", { class: "btn", href: "#/date-review" + (week ? "/" + week : "") }, "Date Review")),
       body);
  await load(body, async () => {
    const [report, dates] = await Promise.all([
      api("/smart-plan" + (week ? "?week=" + week : "")),
      api("/date-review").catch(error => ({ error: error.message })),
    ]);
    const reviews = (dates.items || []).filter(item => item.date_review || item.source_date_review);
    const cards = dateReviewCards(reviews, () => {
      if (!body.isConnected) return;
      toast("Deadline saved. Updating the schedule.");
      viewSmartPlan(week);
      $("#main").focus();
    });
    const reportBody = smartPlanPage(report);
    if (dates.error || cards.length) {
      const pending = reviews.some(item =>
        (item.date_review && !item.date_review.confirmation) ||
        (item.source_date_review && !item.source_date_review.confirmation));
      const reviewPanel = h("details", { class: "card sp-card", open: pending },
        h("summary", null, "Date Review"),
        dates.error ? notice(dates.error) : cards);
      return [reviewPanel, reportBody];
    }
    return reportBody;
  }, "smart-plan");
}

function smartPlanPage(report) {
  const plan = report.plan || {};
  const items = plan.items || [];
  const commitments = report.commitments || [];
  const summary = report.summary || {};
  const week = report.week_start;
  const end = report.week_end || week;
  const days = [];
  for (let index = 0; index < 7; index++) {
    const day = spDate(week);
    day.setDate(day.getDate() + index);
    days.push(spIso(day));
  }
  const nav = h("div", { class: "toolbar sp-nav" },
    button("← Previous week", () => { location.hash = "#/smart-plan/" + spShiftWeek(week, -1); }),
    button("This week", () => { location.hash = "#/smart-plan"; }),
    button("Next week →", () => { location.hash = "#/smart-plan/" + spShiftWeek(week, 1); }),
    h("span", { class: "grow" }),
    chip(report.mode === "demo" ? "Demo data" : "Your planner data", report.mode === "demo" ? "warn" : "ok"),
    chip(plan.solver === "cpsat" ? "CP-SAT" : "Python fallback", "accent"),
    h("span", { class: "muted small" }, "Week " + week + " – " + end));

  const hero = h("section", { class: "card sp-hero" },
    h("p", { class: "sp-kicker" }, "Weekly schedule"),
    h("h2", { class: "sp-headline" }, summary.headline || "No scheduling results yet."),
    h("div", { class: "sp-stats" },
      h("div", { class: "sp-stat" }, h("span", null, "Scheduled"), h("strong", null, String(summary.scheduled_tasks || 0)), h("span", null, spHours(summary.scheduled_minutes))),
      h("div", { class: "sp-stat" }, h("span", null, "On time / Late"), h("strong", null, String(summary.on_time || 0) + " / " + String(summary.late || 0))),
      h("div", { class: "sp-stat" }, h("span", null, "Unscheduled"), h("strong", null, String(summary.dropped || 0))),
      h("div", { class: "sp-stat" }, h("span", null, "Conflicts / Review"), h("strong", null, String((report.conflicts && report.conflicts.summary && report.conflicts.summary.total) || 0) + " / " + String(summary.review || 0)))));

  const warnings = (report.warnings || []).length
    ? notice((report.warnings || []).join(" "), "info") : null;

  const grid = h("div", { class: "sp-grid" }, days.map(date => {
    const mine = items.filter(item => item.date === date).sort((a, b) => a.start.localeCompare(b.start));
    const fixed = commitments.filter(item => item.date === date).sort((a, b) => a.start.localeCompare(b.start));
    const minutes = mine.reduce((total, item) => total + (Number(item.minutes) || 0), 0);
    const day = spDate(date);
    const label = DAY_WITH_DATE.format(day);
    return h("section", { class: "sp-day" + (date === report.today ? " today" : "") },
      h("header", { class: "sp-day-head" },
        h("span", { class: "sp-day-name" }, label),
        h("span", { class: "sp-day-load" }, minutes ? spHours(minutes) : "—")),
      fixed.length ? h("div", { class: "sp-fixed-list" }, fixed.map(item =>
        h("div", { class: "sp-fixed" },
          h("span", { class: "sp-time" }, item.start + "–" + item.end),
          h("span", { class: "sp-fixed-title" }, item.title),
          item.location ? h("span", { class: "sp-loc" }, item.location) : null))) : null,
      mine.length ? h("div", { class: "sp-items" }, mine.map(item => smartPlanItem(item, report)))
        : h("p", { class: "sp-rest" }, fixed.length ? "Fixed commitments only" : "No scheduled work"));
  }));

  const columns = h("div", { class: "sp-columns" },
    smartProfileCard(report.profile),
    smartReviewCard(report.review_plan),
    smartConflictCard(report),
    smartHeldCard(report.held_tasks),
    smartDroppedCard(plan.dropped),
    smartSourcesCard(report));

  return h("div", { class: "sp-page" },
    hero, nav, warnings, grid,
    h("p", { class: "sp-legend muted small" },
      "Scheduling reasons come from fixed commitments, daily limits, and deadlines. " +
      "Unscheduled tasks include the constraint that blocked them."),
    columns);
}

function smartPlanItem(item, report) {
  const facts = (report.plan && report.plan.explanations && report.plan.explanations[item.task_id]) || [];
  const summary = facts.find(fact => fact.kind === "summary");
  const more = facts.filter(fact => fact.kind !== "summary");
  const title = h("div", { class: "sp-item-title" }, item.title);
  const meta = [item.course_key || "", item.chunk_count > 1 ? `Part ${item.chunk_index + 1}/${item.chunk_count}` : ""]
    .filter(Boolean).join(" · ");
  return h("div", { class: "sp-item p" + (Number(item.priority) || 3) },
    h("div", { class: "sp-item-top" },
      h("span", { class: "sp-time" }, item.start + "–" + item.end),
      chip("P" + (item.priority || 3), Number(item.priority) >= 4 ? "warn" : "")),
    title,
    meta ? h("div", { class: "sp-item-meta muted small" }, meta) : null,
    more.length ? h("details", { class: "sp-why" },
      h("summary", null, summary ? summary.text : "Why this time?"),
      more.map(fact => h("p", null, fact.text))) : null);
}

function smartProfileCard(profile) {
  const courses = (profile && profile.courses) || [];
  if (!courses.length) {
    return h("div", { class: "card sp-card" }, h("h3", null, "Learning profile"),
      empty("More quiz results, progress, or self-assessments are needed to estimate mastery."));
  }
  return h("div", { class: "card sp-card" },
    h("h3", null, "Learning profile"),
    h("p", { class: "muted small" }, "Estimates use quiz results, task progress, and self-assessment. Take a short quiz to refine uncertain estimates."),
    courses.map(course => {
      const weak = [...(course.topics || [])].sort((a, b) => (a.mastery || 0) - (b.mastery || 0)).slice(0, 3);
      return h("div", { class: "sp-course" },
        h("div", { class: "sp-course-head" },
          h("span", null, course.course || course.course_key),
          h("span", { class: "muted small" }, Math.round((course.mastery || 0) * 100) + "%")),
        spMeter(course.mastery),
        weak.map(topic => h("div", { class: "sp-topic" },
          h("span", null, topic.topic),
          h("span", { class: "muted small" },
            Math.round((topic.mastery || 0) * 100) + "% · Uncertainty " + Math.round((topic.uncertainty || 0) * 100) + "%"))));
    }));
}

function smartReviewCard(rows) {
  if (!(rows || []).length) {
    return h("div", { class: "card sp-card" }, h("h3", null, "Exam review budget"),
      empty("No upcoming exams to allocate review time for."));
  }
  return h("div", { class: "card sp-card" },
    h("h3", null, "Exam review budget"),
    h("p", { class: "muted small" }, "Time is allocated to up to eight concepts based on mastery, exam weight, and forgetting rate."),
    (rows || []).map(row => h("div", { class: "sp-review" },
      h("div", { class: "sp-course-head" },
        h("span", null, row.title),
        h("span", { class: "muted small" }, String(row.minutes) + " min · P" + row.priority)),
      h("p", { class: "small muted" }, row.reason || ""))));
}

function smartConflictCard(report) {
  const conflicts = (report && report.conflicts && report.conflicts.conflicts) || [];
  const review = (report && report.conflicts && report.conflicts.needs_review) || [];
  return h("div", { class: "card sp-card" },
    h("h3", null, "Conflicts and items to review"),
    conflicts.length ? h("div", { class: "sp-conflicts" }, conflicts.slice(0, 8).map(item =>
      h("div", { class: "sp-conflict" },
        h("div", { class: "sp-conflict-head" },
          chip(SP_RULES[item.rule] || item.rule, item.severity === "blocking" ? "bad" : "warn"),
          h("span", { class: "muted small" }, item.date || "")),
        h("p", null, item.detail || item.explanation || "")))) : empty("No conflicts detected."),
    review.length ? h("div", null,
      h("h4", null, "Needs review"),
      review.slice(0, 6).map(item => h("div", { class: "sp-review" },
        h("div", { class: "sp-course-head" }, h("span", null, item.title),
          h("span", { class: "muted small" }, Math.round((item.confidence || 0) * 100) + "%")),
        h("p", { class: "small muted" }, (item.reasons || []).join(" · "))))) : null);
}

function smartHeldCard(rows) {
  if (!(rows || []).length) return null;
  return h("div", { class: "card sp-card" },
    h("h3", null, "Awaiting confirmation"),
    h("p", { class: "muted small" }, "Confirm these tasks before they enter the schedule."),
    (rows || []).map(item => {
      const reasons = (item.issues || []).filter(issue => issue.review).map(issue => issue.detail);
      return h("div", { class: "sp-review" },
        h("div", { class: "sp-course-head" }, h("span", null, item.title),
          h("span", { class: "muted small" }, Math.round((item.confidence || 0) * 100) + "%")),
        h("p", { class: "small muted" }, reasons.join(" · ") || "Confidence is below the scheduling threshold."));
    }));
}

function smartDroppedCard(rows) {
  if (!(rows || []).length) return null;
  return h("div", { class: "card sp-card" },
    h("h3", null, "Unscheduled tasks"),
    (rows || []).map(item => h("div", { class: "sp-review" },
      h("div", { class: "sp-course-head" },
        h("span", null, item.title),
        chainDrop(item)),
      h("p", { class: "small muted" }, item.detail || ""))));
}
function chainDrop(item) {
  return h("span", { class: "muted small" }, SP_DROP[item.reason_code] || item.reason_code);
}

function smartSourcesCard(report) {
  const sources = report.sources || {};
  const normalization = report.normalization || {};
  const codes = normalization.error_counts || {};
  return h("div", { class: "card sp-card" },
    h("h3", null, "Sources and normalization"),
    h("p", { class: "muted small" },
      `${countText(sources.observations || 0, "source record")} → ${countText(normalization.tasks || 0, "task")}. ` +
      `${normalization.merged || 0} merged, ${normalization.requires_review || 0} to review.`),
    Object.keys(codes).length
      ? h("p", { class: "muted small" }, "Found during normalization · " +
          Object.entries(codes).map(([code, count]) => code + "×" + count).join(", "))
      : null,
    h("p", { class: "muted small" },
      `${countText(sources.commitments || 0, "fixed commitment")} · ${countText(sources.events || 0, "learning event")}`));
}


// ---------------------------------------------------------------- page: conflicts & changes

const CONFLICT_RULES = {
  R0_UNCERTAIN_INPUT: "Missing information",
  R1_TIME_OVERLAP: "Time overlap",
  R2_COMMUTE: "Travel time conflict",
  R3_SOURCE_CONFLICT: "Conflicting sources",
  R4_ANCHOR_BROKEN: "Fixed commitment moved",
  R5_DEADLINE_INVERSION: "Deadline precedes class",
  R6_RECURRENCE: "Recurring change",
  R8_HARD_CONSTRAINT: "Hard constraint"
};

function conflictRule(rule) { return CONFLICT_RULES[rule] || rule || "Other"; }
function conflictSeverity(item) {
  return item.severity === "blocking" ? "bad" : item.severity === "warning" ? "warn" : "accent";
}

// Offline walk/bike minutes between campus locations. The user measures them in a route
// planner and stores them locally; this page never calls a map service and holds no key.
function commuteSection(c) {
  if (!c) return null;
  const rows = c.rows || [];
  const missing = c.missing_pairs || [];
  const table = h("table", { class: "cf-table" },
    h("thead", null, h("tr", null,
      h("th", null, "From"), h("th", null, "To"),
      h("th", null, "Walk"), h("th", null, "Bike"), h("th", null, "Source"))),
    h("tbody", null, rows.map(r => h("tr", null,
      h("td", null, r.from || ""), h("td", null, r.to || ""),
      h("td", null, String(r.walk) + " min"), h("td", null, String(r.bike) + " min"),
      h("td", { class: "muted small" }, r.source || "")))));
  return h("div", { class: "card cf-commute-card" },
    h("div", { class: "toolbar" },
      chip("Travel times", "accent"),
      chip(c.loaded ? countText(rows.length, "route") + " loaded" : "Not set up", c.loaded ? "ok" : "warn"),
      h("span", { class: "grow" }),
      h("span", { class: "muted small" }, c.loaded ? String(c.source || "") : "Run commute-init to create a template")),
    c.loaded && rows.length ? table
      : notice(c.loaded ? "No measured travel routes yet." :
        "The travel-time file is missing. The checker uses a 20-minute estimate until you add walking and cycling times.", "info"),
    c.loaded ? h("p", { class: "small muted" },
      "Each route includes a safety buffer of " + String(c.safety_buffer_minutes) + " min. Unlisted routes use a " +
      String(c.fallback_minutes) + " min estimate and generate warnings.") : null,
    missing.length ? h("p", { class: "small muted" },
      "Unmeasured routes (" + String(missing.length) + ") · " +
      missing.slice(0, 6).map(p => p.from + " ↔ " + p.to).join(", ") +
      (missing.length > 6 ? " …" : "")) : null,
    h("p", { class: "small muted" },
      "Walking and cycling estimates are entered manually and used offline."));
}

function commuteDetail(item) {
  const c = item.commute;
  if (!c || c.same) return null;
  const mode = (label, key, needed) => {
    const ok = c.gap_minutes >= needed;
    return h("span", { class: "cf-mode " + (ok ? "ok" : "no") },
      label + " " + String(c[key] + c.buffer) + " min (" + (ok ? "enough time" : "too little time") + ")");
  };
  return h("div", { class: "cf-commute" },
    h("span", { class: "muted small" }, (c.from || "?") + " → " + (c.to || "?")),
    h("span", { class: "muted small" }, "Available gap " + String(c.gap_minutes) + " min · Buffer " + String(c.buffer) + " min"),
    mode("Walk", "walk", c.walk_needed),
    mode("Bike", "bike", c.bike_needed),
    c.estimated ? chip("Estimated. Check travel time.", "warn") : chip(String(c.source || "Measured"), "ok"));
}

async function viewConflicts() {
  const body = h("div");
  show(pageHead("Conflicts and Changes", "Check timetable changes for overlaps and travel time.",
       "Conflict checks run locally. Import your timetable from TUMonline and review the source for each proposed change."),
       body);
  await load(body, async () => conflictsPage(await api("/conflicts")));
}

function conflictsPage(data) {
  const refresh = async () => show(conflictsPage(await api("/conflicts")));
  const ackOne = async id => {
    try {
      await api("/conflicts/ack", { ids: [id], confirm: true });
      toast("Marked as reviewed.");
      await refresh();
    } catch (e) { toast(e.message, true); }
  };
  const ingest = async () => {
    const box = h("textarea", { rows: "12", class: "cf-input", spellcheck: "false",
      placeholder: 'Paste [{"id":"chg-001", ...}] or {"changes":[...]}' });
    const ok = await confirmDialog("Import timetable changes", [
      h("p", { class: "muted small" }, "Changes are saved locally. An existing change with the same ID is replaced."), box
    ], "Import and check");
    if (!ok) return;
    let payload;
    try { payload = JSON.parse(box.value); }
    catch (e) { toast("Enter valid JSON.", true); return; }
    const changes = Array.isArray(payload) ? payload : payload && payload.changes;
    if (!Array.isArray(changes) || !changes.length) { toast("Provide a list with at least one timetable change.", true); return; }
    try {
      await api("/conflicts/ingest", { changes, confirm: true });
      toast("Changes imported. Checking for conflicts.");
      await refresh();
    } catch (e) { toast(e.message, true); }
  };
  const importCommute = async () => {
    const box = h("textarea", { rows: "10", class: "cf-input", spellcheck: "false",
      placeholder: 'Paste {"entries":[{"from":"HN · Campus","to":"Bahnhof","walk":18,"bike":8}]}' });
    const ok = await confirmDialog("Add travel times", [
      h("p", { class: "muted small" },
        "Paste walking and cycling times in minutes. New values replace existing times for the same route."), box
    ], "Save and recheck");
    if (!ok) return;
    let payload;
    try { payload = JSON.parse(box.value); }
    catch (e) { toast("Enter valid JSON.", true); return; }
    const entries = Array.isArray(payload) ? payload : payload && payload.entries;
    if (!Array.isArray(entries) || !entries.length) { toast("Provide an entries list with at least one route.", true); return; }
    try {
      await api("/conflicts/commute", { entries, confirm: true });
      toast("Travel times saved. Checking for conflicts.");
      await refresh();
    } catch (e) { toast(e.message, true); }
  };

  const calendarButton = button("Import TUMonline timetable…", async () => {
    calendarButton.disabled = true;
    try {
      const today = berlinDate();
      const first = h("input", { type: "date", class: "field", value: data.semester?.start || shiftDays(today, -7) });
      const last = h("input", { type: "date", class: "field", value: data.semester?.end || shiftDays(today, 120) });
      const read = await confirmDialog("Read TUMonline timetable", [
        h("p", { class: "small muted" }, "Choose the dates to import. Your first import sets the date range for conflict checks."),
        h("label", { class: "form-row" }, h("span", null, "Start date"), first),
        h("label", { class: "form-row" }, h("span", null, "End date"), last),
      ], "Read and preview");
      if (!read) return;
      if (!first.value || !last.value || first.value > last.value) throw new ApiError("Choose a valid start and end date.");
      const period = { start: first.value, end: last.value };
      const preview = await api("/conflicts/calendar", period);
      if (!calendarButton.isConnected) return;
      const counts = `${preview.new} new, ${preview.existing} already present, ${preview.different} changed, ${preview.skipped} skipped.`;
      const differenceHint = preview.different ? "Existing events with a different time or location are kept. Use Import timetable changes to submit verified changes." : "";
      if (!preview.new) { toast(counts + differenceHint); return; }
      const save = await confirmDialog("Confirm timetable import", [
        h("p", null, counts),
        differenceHint ? h("p", { class: "small muted" }, differenceHint) : null,
        h("ul", { class: "small" }, preview.examples.map(c => h("li", null,
          `${c.date} ${c.start}–${c.end} · ${c.title} · ${c.location || "Location to be confirmed"}`))),
        preview.new > preview.examples.length ? h("p", { class: "small muted" }, `Showing the first ${countText(preview.examples.length, "event")}.`) : null,
      ], `Import ${countText(preview.new, "event")}`);
      if (!save) return;
      const result = await api("/conflicts/calendar", { ...period, preview: preview.preview, confirm: true });
      toast(`Imported ${countText(result.imported, "event")}.`);
      if (calendarButton.isConnected) await refresh();
    } catch (e) { toast(e.message, true); }
    finally { calendarButton.disabled = false; }
  }, "btn");

  const actions = h("div", { class: "toolbar" },
    calendarButton,
    button("Import timetable changes…", ingest, "btn ghost"),
    button("Add travel times…", importCommute, "btn ghost"),
    button("Refresh", () => refresh(), "btn ghost"),
    h("span", { class: "grow" }),
    h("span", { class: "muted small" }, data.timezone ? "Time zone " + data.timezone : ""));

  if (data.setup_required) {
    return [actions,
      notice(data.hint || "No baseline timetable yet.", "info"),
      h("div", { class: "card" },
        h("p", null, "To create a timetable manually, run these commands in the project directory and fill in the generated files."),
        h("pre", { class: "code" }, "python -I conflict_engine.py init\npython -I conflict_engine.py commute-init"),
        h("p", { class: "muted small" }, "Include the location and tutorial group for each event. Use the same location names in the travel-time table."))];
  }

  const s = data.summary || {};
  const evidence = item => {
    const e = item.evidence || {};
    return h("details", { class: "cf-evidence" },
      h("summary", { class: "small" }, "View evidence"),
      h("p", { class: "small" }, "Source ", e.source || "Not recorded",
        " · Role ", e.confirmed_by || "Unknown", " · Confidence ", String(item.confidence ?? "")),
      e.quote ? h("p", { class: "cf-quote small" }, "Original text " + e.quote) : null,
      item.commute && !item.commute.estimated
        ? h("p", { class: "small" }, "Travel data ", item.commute.source || "Not recorded",
            item.commute.measured_at ? " · measured " + item.commute.measured_at : "")
        : null,
      e.url ? external(e.url, "Open original ↗") : null);
  };
  const card = (item, kind) => h("div", { class: "card" },
    h("div", { class: "toolbar" },
      chip(conflictRule(item.rule), kind === "review" ? "accent" : conflictSeverity(item)),
      item.severity ? chip(item.severity === "blocking" ? "Blocking" : "Warning", conflictSeverity(item)) : null,
      chip(item.date || "", ""),
      item.course_key ? chip(item.course_key, "accent") : null,
      item.recurrence_week ? chip("Week " + item.recurrence_week, "warn") : null,
      h("span", { class: "grow" }),
      item.acked ? chip("Reviewed", "ok")
        : button("Mark as reviewed", () => ackOne(item.id), "btn tiny")),
    h("p", null, item.explanation || item.reason || ""),
    commuteDetail(item),
    (item.suggestions || []).length
      ? h("ul", { class: "small muted" }, item.suggestions.map(x =>
          h("li", null, (x.note || x.action || "Suggestion") + " (confirmation required)")))
      : null,
    kind === "review"
      ? h("p", { class: "small muted" }, item.source ? "Source " + item.source : null)
      : evidence(item));

  const conflicts = data.conflicts || [];
  const reviews = data.needs_review || [];
  const opportunities = data.opportunities || [];
  return [actions,
    h("div", { class: "toolbar" },
      chip(`Blocking ${s.blocking || 0}`, "bad"),
      chip(`Warnings ${s.warning || 0}`, "warn"),
      chip(`To review ${s.needs_review || 0}`, "accent"),
      chip(`Freed slots ${s.opportunities || 0}`, "ok")),
    commuteSection(data.commute),
    h("h2", null, "Detected conflicts"),
    conflicts.length
      ? h("div", { class: "list" }, conflicts.map(c => card(c, "conflict")))
      : empty("No conflicts detected."),
    h("h2", null, "Needs review"),
    reviews.length
      ? h("div", { class: "list" }, reviews.map(r => card(r, "review")))
      : empty("Nothing to review."),
    h("h2", null, "Freed time slots"),
    opportunities.length
      ? h("div", { class: "list" }, opportunities.map(o =>
          h("div", { class: "card" }, h("p", null, o.explanation || ""))))
      : empty("No time slots freed.")];
}

// ---------------------------------------------------------------- router

function retrievalParameter(value) {
  try { return value ? decodeURIComponent(value) : ""; }
  catch { return ""; }
}

function viewRetrieval(courseHint, questionHint) {
  const query = h("input", { class: "field", "aria-label": "Search query", maxlength: 400,
    value: retrievalParameter(questionHint), placeholder: "Enter a topic or question" });
  const course = h("input", { class: "field", "aria-label": "Course code", maxlength: 40,
    value: retrievalParameter(courseHint), placeholder: "Course code (optional)" });
  const mode = h("select", { class: "field", "aria-label": "Search mode" },
    h("option", { value: "keyword" }, "Keyword"),
    h("option", { value: "semantic" }, "Semantic (local model required)"),
    h("option", { value: "hybrid" }, "Hybrid (local model required)"));
  const output = h("div", { class: "list", "aria-live": "polite" });
  let revision = 0;
  const search = async () => {
    const current = ++revision;
    if (!query.value.trim()) { output.replaceChildren(notice("Enter a search query.")); return; }
    output.replaceChildren(spinner("Searching materials…"));
    try {
      const result = await api("/retrieval/search", { query: query.value, course: course.value, mode: mode.value });
      if (current !== revision) return;
      const rows = result.results.map(r => h("article", { class: "card" },
        h("h3", null, r.file),
        h("p", { class: "muted small" }, [r.course, r.page ? "PDF p. " + r.page : ""].filter(Boolean).join(" · ")),
        h("p", null, r.text)));
      output.replaceChildren(...[
        result.semantic_indexed === false ? notice("Build the semantic index for this course and model before searching.") : null,
        ...rows,
        rows.length ? null : empty(result.ready ? "No matching materials." : "Build the local index before searching."),
      ].filter(Boolean));
    } catch (e) {
      if (current === revision) output.replaceChildren(notice(e.message));
    }
  };
  const rebuild = async () => {
    const semantic = mode.value !== "keyword";
    const proceed = await confirmDialog("Update local index",
      h("p", null, semantic ? "Read your materials and create embeddings on this computer." : "Read your materials and build a keyword index on this computer."), "Update index");
    if (!proceed) return;
    const current = ++revision;
    output.replaceChildren(spinner("Updating local index…"));
    try {
      const result = await api("/retrieval/rebuild", { semantic, confirm: true });
      if (current !== revision) return;
      output.replaceChildren(h("p", null, result.indexed + " indexed, " + result.unchanged +
        " reused, " + result.skipped.length + " skipped."),
        h("ul", null, result.skipped.map(r => h("li", null, r.name + " · " + r.reason))));
    } catch (e) {
      if (current === revision) output.replaceChildren(notice(e.message));
    }
  };
  query.addEventListener("keydown", event => { if (event.key === "Enter") search(); });
  show(pageHead("Materials Search", "Search local course materials and find the original passage and page."),
    h("div", { class: "toolbar" }, query, course, mode,
      button("Search", search, "btn primary"), button("Update index", rebuild, "btn ghost")),
    output);
  if (query.value) search();
}

function route() {
  const parts = (location.hash.replace(/^#\/?/, "") || "").split("/").filter(Boolean);
  const [page, arg, sub] = parts;
  document.querySelectorAll(".sidebar a[data-nav]").forEach(a => {
    const nav = a.dataset.nav;
    const on = nav === (page === "course" ? "courses" : page === "history" ? "plan" : page || "board");
    a.classList.toggle("active", on);
    if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    // On narrow screens the rail is a sideways strip: bring the current page's item into view.
    const strip = a.closest(".sidebar");
    if (on && strip && strip.scrollWidth > strip.clientWidth) {
      const aBox = a.getBoundingClientRect(), sBox = strip.getBoundingClientRect();
      strip.scrollLeft += (aBox.left - sBox.left) - (sBox.width - aBox.width) / 2;
    }
  });
  updateTopbar();
  $("#reader").hidden = true;
  timer.render = timer.tickView = null;
  if (page !== "focus") toggleZen(false);
  if (!token()) {
    show(h("h1", null, "TUM Study Helper"),
         notice("Open this page from the Study Helper launcher to start a new session."));
    return;
  }
  if (!timer.state) timerCall("/focus").catch(() => null);  // the title and sidebar show a running timer everywhere
  if (page === "deadlines") { location.replace("#/history"); return; }  // the old deadlines page
  if (page === "focus") viewFocus();
  else if (page === "stats") viewStats(arg === "history" ? "history" : "overview");
  else if (page === "plan" && /^\d{4}-\d{2}-\d{2}$/.test(arg || "")) viewPlan(arg);
  else if (page === "history" || page === "plan") viewPlan();
  else if (page === "courses") viewCourses();
  else if (page === "course" && /^\d+$/.test(arg || "")) viewCourse(Number(arg), sub);
  else if (page === "grades") viewGrades();
  else if (page === "artemis") viewExercises(/^\d+$/.test(arg || "") ? Number(arg) : null);
  else if (page === "retrieval") viewRetrieval(arg, sub);
  else if (page === "conflicts") viewConflicts();
  else if (page === "smart-plan") viewSmartPlan(arg);
  else if (page === "sync") viewSync();
  else if (page === "date-review") viewDateReview(arg);
  else if (page === "tumonline") viewTumonline(arg);
  else viewBoard();
  $("#main").focus();
}

window.addEventListener("hashchange", route);
setInterval(updateTopbar, 60000);
route();
