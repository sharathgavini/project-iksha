"use strict";

const main = document.getElementById("main");
const status = document.getElementById("status");

/* Text from the catalogue is only ever added as text, never as markup. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (value === true) node.setAttribute(name, "");
    else if (value !== false && value != null) node.setAttribute(name, value);
  }
  node.append(...children.flat().filter((child) => child != null && child !== false));
  return node;
}

function size(bytes) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let unit = 0;
  while (bytes >= 1000 && unit < units.length - 1) { bytes /= 1000; unit += 1; }
  return `${unit ? bytes.toFixed(1) : bytes} ${units[unit]}`;
}

function count(number, one, many = `${one}s`) {
  return `${number.toLocaleString()} ${number === 1 ? one : many}`;
}

const time = (stamp) => (stamp ? new Date(stamp).toLocaleString() : "never");

let edits = 0;

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("Iksha is not running. Start it again with: iksha review");
  }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  if (body !== undefined && path !== "/api/open") edits += 1; // Pages that were built before may show old data.
  return data;
}

function table(caption, heads, rows) {
  return el("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": caption }, el("table", {},
    el("caption", { class: "muted" }, caption),
    el("thead", {}, el("tr", {}, heads.map(([text, kind]) => el("th", { scope: "col", class: kind }, text)))),
    el("tbody", {}, rows)));
}

function figures(items) {
  return el("dl", { class: "figures" }, items.map(([name, value]) => el("div", {}, el("dt", {}, name), el("dd", {}, value))));
}

function duration(value) {
  const minutes = Math.round(value / 60);
  if (minutes < 1) return "less than a minute";
  return minutes < 60 ? `about ${minutes} min` : `about ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

const minutes = (value) => (value >= 3600 ? `${Math.floor(value / 3600)}:${String(Math.floor(value / 60) % 60).padStart(2, "0")}` : Math.floor(value / 60))
  + `:${String(Math.floor(value % 60)).padStart(2, "0")}`;
const seconds = (value) => `${Math.floor(value / 60)}:${(value % 60).toFixed(2).padStart(5, "0")}`;
/* Ends are rounded down, because a clip must not end after its recording. */
const clock3 = (value) => Math.floor(value * 1000) / 1000;
const fileName = (path) => path.split(/[\\/]/).pop();
const clockTime = (stamp) => stamp.replace("T", " ");
const around = (path) => /\.(insv|360)$/i.test(path); // A 360 camera wrote it. A browser cannot show these files.

/* Messages float above the page and go away on their own. */
let sayTimer = 0;
function say(text, undo) {
  clearTimeout(sayTimer);
  status.replaceChildren(...(text ? [el("span", {}, text)] : []), ...(undo ? [el("button", { onclick: () => { say(""); undo(); } }, "Undo")] : []));
  if (text) sayTimer = setTimeout(() => say(""), Math.max(5000, text.length * 90));
}

const ICONS = {
  find: "M18 11a7 7 0 1 1-14 0 7 7 0 0 1 14 0zM20 20l-4-4", library: "M3 4h8v7H3zM13 4h8v16h-8zM3 13h8v7H3z",
  clips: "M4 4h16v16H4zM8 4v16M16 4v16M4 12h4M16 12h4", review: "m4 12 5 5L20 6",
  sources: "M4 4h16v6H4zM4 14h16v6H4zM7 7h.01M7 17h.01", auto: "M12 4a8 8 0 0 0 0 16zM12 4a8 8 0 0 1 0 16",
  light: "M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0zM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.4 1.4M17.6 17.6 19 19M5 19l1.4-1.4M17.6 6.4 19 5",
  dark: "M20 14A8 8 0 0 1 10 4a8 8 0 1 0 10 10z", back: "m15 5-7 7 7 7", next: "m9 5 7 7-7 7", play: "M8 5v14l11-7z", pause: "M8 5v14M16 5v14",
  sound: "M4 9v6h4l5 4V5L8 9zM16 9a4 4 0 0 1 0 6", muted: "M4 9v6h4l5 4V5L8 9zM17 10l4 4M21 10l-4 4", full: "M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5",
  plus: "M12 5v14M5 12h14", save: "M12 4v11M7 11l5 5 5-5M5 20h14", close: "M6 6l12 12M18 6 6 18",
};
function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  if (name === "play") svg.classList.add("solid");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

/* Pictures load only near the screen and three at a time. A browser keeps six connections, and a slow drive
   must never use all of them, because then a click would have to wait. */
const wanted = new Set();
let loading = 0;
const watcher = new IntersectionObserver((entries) => {
  for (const { target, isIntersecting } of entries) isIntersecting ? wanted.add(target) : wanted.delete(target);
  loadPictures();
}, { rootMargin: "300px" });
function loadPictures() {
  while (loading < 3 && wanted.size) {
    const [img] = wanted;
    wanted.delete(img);
    if (!img.isConnected) continue;
    watcher.unobserve(img);
    loading += 1;
    const done = () => { loading -= 1; loadPictures(); };
    img.addEventListener("load", done, { once: true });
    img.addEventListener("error", done, { once: true });
    img.src = img.dataset.src;
  }
}
const preview = (id, at) => `/media/preview?id=${id}${at == null ? "" : `&at=${clock3(at)}`}`;
function picture(src) {
  const img = el("img", { "data-src": src, alt: "", onload: () => img.classList.add("in"), onerror: noPicture });
  watcher.observe(img);
  return img;
}

let asking = false; // One question is enough for a page full of pictures.
/* A picture or player only knows that it failed. The server knows why, for example that the drive is out of reach. */
async function explain(src, otherwise) {
  if (asking) return;
  asking = true;
  const here = location.hash;
  try {
    const answer = await fetch(src, { headers: { Range: "bytes=0-0" } });
    const reason = answer.status === 404 ? (await answer.json()).error : otherwise;
    if (reason && location.hash === here) say(reason);
  } catch { say("Iksha does not answer. Is it still running?"); } finally { asking = false; }
}
function noPicture(event) { event.target.hidden = true; explain(event.target.src); }

/* A long list is drawn in parts, so that opening it takes the same time for ten and for ten thousand entries. */
function grow(box, items, make, step = 60) {
  let next = 0;
  const end = el("div", { class: "more" });
  const add = () => { end.before(...items.slice(next, next += step).map(make)); if (next >= items.length) { near.disconnect(); end.remove(); } };
  const near = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) add(); }, { rootMargin: "800px" });
  box.append(end);
  near.observe(end);
  add();
  return box;
}
