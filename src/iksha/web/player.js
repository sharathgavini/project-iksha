"use strict";

/* One recording, above the page it was opened from. The page below stays as it is, so going back takes no time. */

const box = document.getElementById("player");
let film = null; // The open recording: {id, item, media, length, cut, clip, view}
let hits = []; // The moments of the last search, to mark them in the strip.
let words = ""; // What was searched, as the first label of a clip.
let neighbours = []; // The addresses of the list that it was opened from.
let muted = false;

const PARTS = 10;

function parseTime(text) {
  const value = text.trim().split(":").reduce((sum, part) => sum * 60 + (part.trim() === "" ? NaN : Number(part)), 0);
  return Number.isFinite(value) && value >= 0 ? value : NaN;
}

/* Shown before anything is asked, with the picture that was clicked. */
function openStage(id, still) {
  film = { id, item: null, media: null, length: 0, cut: [0, 0], clip: null, now: 0, view: [0, 0] };
  box.replaceChildren(
    el("div", { id: "stage" }, still,
      el("div", { class: "over top glass" }, el("button", { class: "icon", id: "player-back", "aria-label": "Back", title: "Back (Esc)", onclick: leave }, icon("back")))),
    el("div", { id: "line" }), el("aside", { id: "side" }));
  box.hidden = false;
  for (const part of [main, document.getElementById("bar")]) part.inert = true;
  document.documentElement.classList.add("watching");
}

function closeStage() {
  if (!film) return;
  if (film.media) { film.media.pause(); film.media.removeAttribute("src"); film.media.load(); } // Stops reading from the drive.
  film = null;
  box.hidden = true;
  box.replaceChildren();
  for (const part of [main, document.getElementById("bar")]) part.inert = false;
  document.documentElement.classList.remove("watching");
}

/* Fills in what the catalogue knows. Called again after each change of a clip. */
async function fillStage(start, end) {
  const mine = film;
  let item;
  try {
    item = await api(`/api/recording?id=${encodeURIComponent(mine.id)}`);
  } catch (error) {
    if (film === mine) { document.getElementById("side").replaceChildren(el("p", {}, error.message)); say(error.message); }
    return;
  }
  if (film !== mine) return;
  const first = !mine.item;
  mine.item = item;
  mine.length = (item.metadata && item.metadata.duration) || 0;
  if (first) {
    mine.cut = [start || 0, end > start ? end : Math.min((start || 0) + 10, mine.length)];
    mine.now = start || 0;
    box.setAttribute("aria-label", fileName(item.paths[0]));
    showMedia(item, mine.now);
    if (mine.length) drawLine();
  }
  drawSide();
  if (mine.length) { marks(); cutChanged(true); }
}

function outside(item, big) {
  const open = async (button, folder) => {
    button.disabled = true;
    if (film && film.media) film.media.pause();
    try {
      await api("/api/open", { location_id: item.location_id, folder });
      say(folder ? "The folder opens on this computer." : "It opens in its own program. That window may appear behind the browser.");
    } catch (error) { say(error.message); }
    button.disabled = false;
  };
  const text = around(item.paths[0]) ? "Play in the 360 app" : "Open in its app";
  return [el("button", { class: big ? "main big" : around(item.paths[0]) ? "main" : null, onclick: (event) => open(event.currentTarget, false) }, big && icon("play"), text),
    !big && el("button", { onclick: (event) => open(event.currentTarget, true) }, "Show in folder")].filter(Boolean);
}

function showMedia(item, at) {
  const stage = document.getElementById("stage");
  const instead = (text) => {
    if (film && film.media) { film.media.remove(); film.media = null; }
    stage.querySelector(".controls")?.remove();
    stage.querySelector(".instead")?.remove();
    stage.append(el("div", { class: "instead glass" }, el("p", {}, text), outside(item, true),
      film.length > 0 && at > 0 && el("p", { class: "note" }, `The moment starts at ${minutes(at)}.`)));
  };
  if (around(item.paths[0])) return instead("This is a 360 recording. Its own app shows it in all directions.");
  if (!film.length) return;
  if (!item.playable) return instead("A browser cannot play this kind of file. Its own app can.");
  const src = `/media/play?id=${item.location_id}`;
  const video = Boolean(item.metadata.video);
  const media = film.media = el(video ? "video" : "audio", { src, preload: "auto", playsinline: true });
  media.muted = muted;
  media.addEventListener("loadedmetadata", () => { if (at > 0) media.currentTime = at; }, { once: true });
  media.addEventListener("loadeddata", () => media.classList.add("in"), { once: true });
  media.addEventListener("error", () => {
    if (!film || film.media !== media) return;
    instead("This recording does not play here now. You can still save clips.");
    explain(src, "");
  });
  for (const name of ["play", "pause", "ended"]) media.addEventListener(name, playing);
  media.addEventListener("seeked", tick);
  media.addEventListener("click", toggle);
  stage.append(media, el("div", { class: "over controls glass" },
    el("button", { class: "icon", "aria-label": "Previous", title: "Previous (P)", onclick: () => step(-1), disabled: neighbours.length < 2 }, icon("back")),
    el("button", { class: "icon", id: "toggle", "aria-label": "Play", title: "Play or pause (Space)", onclick: toggle }, icon("play")),
    el("span", { id: "clock" }, minutes(at)),
    el("button", { class: "icon", id: "mute", "aria-label": "Sound", "aria-pressed": String(!muted), title: "Sound (M)", onclick: mute }, icon(muted ? "muted" : "sound")),
    video && el("button", { class: "icon", "aria-label": "Full screen", title: "Full screen (F)", onclick: full }, icon("full")),
    el("button", { class: "icon", "aria-label": "Next", title: "Next (N)", onclick: () => step(1), disabled: neighbours.length < 2 }, icon("next"))));
  media.play().catch(() => {}); // Some browsers want a click first. Then the button is there.
}

const full = () => (document.fullscreenElement ? document.exitFullscreen() : document.getElementById("stage").requestFullscreen?.());
function toggle() {
  const media = film && film.media;
  if (!media) return;
  film.until = null;
  media.paused ? media.play().catch((error) => say(`Playback failed: ${error.message}`)) : media.pause();
}
function mute() {
  muted = !muted;
  if (film && film.media) film.media.muted = muted;
  const button = document.getElementById("mute");
  if (button) { button.replaceChildren(icon(muted ? "muted" : "sound")); button.setAttribute("aria-pressed", String(!muted)); }
}
function playing() {
  const button = document.getElementById("toggle");
  if (!button || !film || !film.media) return;
  const on = !film.media.paused;
  button.replaceChildren(icon(on ? "pause" : "play"));
  button.setAttribute("aria-label", on ? "Pause" : "Play");
  tick();
}
/* Runs once per frame while it plays, and only moves two lines. */
function tick() {
  const mine = film;
  if (!mine || !mine.media) return;
  mine.now = mine.media.currentTime;
  if (mine.until != null && mine.now >= mine.until) { mine.until = null; mine.media.pause(); }
  head();
  cancelAnimationFrame(mine.frame);
  if (!mine.media.paused) mine.frame = requestAnimationFrame(tick);
}
function head() {
  const clock = document.getElementById("clock");
  if (clock) clock.textContent = `${minutes(film.now)} / ${minutes(film.length)}`;
  for (const [id, from, to] of [["whole", 0, film.length], ["near", ...film.view]]) {
    const strip = document.getElementById(id);
    if (!strip) continue;
    const share = (film.now - from) / (to - from || 1);
    const line = strip.querySelector(".now");
    line.hidden = share < 0 || share > 1;
    line.style.transform = `translateX(${share * film[id]}px)`;
  }
}
function seek(value) {
  film.now = Math.max(0, Math.min(film.length, value));
  if (film.media) film.media.currentTime = film.now;
  head();
}

/* Two strips: the whole recording to move around in, and the time near the clip to set it exactly. */
function drawLine() {
  const drag = (strip, move) => strip.addEventListener("pointerdown", (event) => {
    if (event.button) return;
    const area = strip.getBoundingClientRect();
    const edge = event.target.closest("[data-edge]");
    const go = (e) => move(Math.max(0, Math.min(1, (e.clientX - area.left) / area.width)), edge);
    strip.setPointerCapture(event.pointerId);
    go(event);
    const stop = () => { strip.removeEventListener("pointermove", go); if (edge) cutChanged(true); };
    strip.addEventListener("pointermove", go);
    strip.addEventListener("pointerup", stop, { once: true });
    strip.addEventListener("pointercancel", stop, { once: true });
  });
  const handle = (edge, label) => el("span", {
    "data-edge": edge, role: "slider", tabindex: "0", "aria-label": label, onkeydown: (event) => {
      const by = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!by) return;
      event.preventDefault();
      event.stopPropagation();
      setEdge(edge, film.cut[edge] + by * (event.shiftKey ? 1 : 0.1));
      cutChanged(true);
    },
  });
  const whole = el("div", { id: "whole", class: "strip" }, el("span", { class: "parts" }), el("span", { class: "marks" }), el("span", { class: "range" }), el("span", { class: "now" }));
  const near = el("div", { id: "near", class: "strip" }, el("span", { class: "range" }, handle(0, "Start of the clip"), handle(1, "End of the clip")), el("span", { class: "now" }));
  drag(whole, (share) => seek(share * film.length));
  drag(near, (share, edge) => {
    const at = film.view[0] + share * (film.view[1] - film.view[0]);
    if (edge) setEdge(Number(edge.dataset.edge), at); else seek(at);
  });
  document.getElementById("line").replaceChildren(whole, el("div", { class: "ends" }, el("span", {}, "0:00"), el("span", { class: "hint" }), el("span", {}, minutes(film.length))),
    near, el("div", { class: "ends" }, el("span", { id: "near-from" }), el("span", {}, "Drag the edges to set the clip"), el("span", { id: "near-to" })));
  measure();
  if (film.item.metadata.video) setTimeout(parts, 900, film); // The video itself comes first.
}
function measure() {
  for (const id of ["whole", "near"]) film[id] = document.getElementById(id)?.clientWidth || 0;
}

/* One small picture after the other, and none once the recording is closed. */
async function parts(mine) {
  const strip = film === mine && document.querySelector("#whole .parts");
  if (!strip) return;
  const places = Array.from({ length: PARTS }, () => el("span", {}));
  strip.append(...places);
  for (const [i, place] of places.entries()) {
    if (film !== mine) return;
    const img = el("img", { alt: "", src: preview(mine.id, mine.length * (i + 0.5) / PARTS) });
    try { await img.decode(); place.append(img); } catch { /* This place has no picture. */ }
  }
}

function setEdge(edge, value) {
  const cut = film.cut;
  const at = Math.max(0, Math.min(film.length, value));
  cut[edge] = edge ? Math.max(at, cut[0] + 0.1) : Math.min(at, cut[1] - 0.1);
  cut[edge] = Math.max(0, Math.min(film.length, cut[edge]));
  seek(cut[edge]);
  cutChanged();
}
function cutChanged(settled) {
  const { cut, length } = film;
  if (settled) {
    const room = Math.max(5, (cut[1] - cut[0]) * 0.75);
    film.view = [Math.max(0, cut[0] - room), Math.min(length, cut[1] + room)];
    document.getElementById("near-from").textContent = minutes(film.view[0]);
    document.getElementById("near-to").textContent = minutes(film.view[1]);
  }
  for (const [id, from, to] of [["whole", 0, length], ["near", ...film.view]]) {
    const range = document.querySelector(`#${id} .range`);
    range.style.left = `${Math.max(0, (cut[0] - from) / (to - from)) * 100}%`;
    range.style.right = `${Math.max(0, (to - cut[1]) / (to - from)) * 100}%`;
  }
  for (const [i, name] of ["start", "end"].entries()) {
    const input = document.getElementById(`clip-${name}`);
    if (input && document.activeElement !== input) input.value = seconds(cut[i]);
    const handle = document.querySelector(`[data-edge="${i}"]`);
    handle.setAttribute("aria-valuenow", cut[i].toFixed(1));
    handle.setAttribute("aria-valuemin", "0");
    handle.setAttribute("aria-valuemax", length.toFixed(1));
    handle.setAttribute("aria-valuetext", seconds(cut[i]));
  }
  head();
}
function marks() {
  const found = hits.filter((hit) => hit.content_id === film.item.content_id);
  const mark = (range, kind) => {
    const node = el("span", { class: kind });
    node.style.left = `${range.start / film.length * 100}%`;
    node.style.width = `${(range.end - range.start) / film.length * 100}%`;
    return node;
  };
  document.querySelector("#whole .marks").replaceChildren(...found.map((hit) => mark(hit, "hit-mark")), ...(film.ideas || []).map((idea) => mark(idea, "idea-mark")), ...film.item.items.map((clip) => mark(clip, "clip-mark")));
  document.querySelector("#line .hint").textContent = [found.length && "Marks above: fits your search", film.ideas && film.ideas.length && "Bands: suggestions", film.item.items.length && "Marks below: your clips"].filter(Boolean).join(". ");
}

function drawSide() {
  const { item, length } = film;
  const range = (at) => playFrom(at.start, at.end);
  const found = hits.filter((hit) => hit.content_id === item.content_id).sort((a, b) => a.start - b.start);
  const side = document.getElementById("side");
  const top = side.scrollTop;
  side.replaceChildren(...[
    el("div", {}, el("h2", { class: "path" }, fileName(item.paths[0])), el("p", { class: "note" }, describe(item)),
      item.metadata && item.metadata.captured_at && el("p", { class: "note" }, `Captured ${clockTime(item.metadata.captured_at).slice(0, 19)}`)),
    el("div", { class: "actions" }, outside(item)),
    length > 0 && clipCard(),
    length >= 30 && item.metadata.video && (film.ideasCard ||= ideasCard()),
    item.items.length > 0 && el("div", {}, el("h3", {}, "Clips in this recording"), item.items.map((clip) => el("div", { class: "line" },
      el("button", { class: "plain", onclick: () => range(clip) }, `${minutes(clip.start)} to ${minutes(clip.end)}`, el("span", { class: "note" }, clip.labels.join(", ") || "no label")),
      el("button", { class: "small", "aria-label": `Change the clip at ${minutes(clip.start)}`, onclick: () => { film.clip = clip; film.cut = [clip.start, clip.end]; drawSide(); cutChanged(true); seek(clip.start); } }, "Change"),
      el("button", { class: "small", "aria-label": `Remove the clip at ${minutes(clip.start)}`, onclick: () => removeClip(clip) }, "Remove")))),
    found.length > 1 && el("div", {}, el("h3", {}, "Also fits in this recording"), el("div", { class: "actions" }, found.map((hit) => el("button", {
      class: "small", onclick: () => { film.cut = [hit.start, hit.end]; film.clip = null; cutChanged(true); playFrom(hit.start); },
    }, minutes(hit.start))))),
    el("details", {}, el("summary", {}, item.paths.length > 1 ? `Where its ${item.paths.length} copies are` : "Where this file is"), el("ul", {}, item.paths.map((path) => el("li", { class: "path" }, path)))),
  ].filter(Boolean));
  side.scrollTop = top;
}

/* Short clips that Iksha would cut out of a long video. The card stays while the clips around it change. */
function ideasCard() {
  const about = el("input", { id: "ideas-about", "aria-label": "What should the clips show?", placeholder: "Anything good, or for example: fast descent", maxlength: "300", autocomplete: "off" });
  const list = el("div", { id: "ideas", "aria-live": "polite" });
  const button = el("button", { type: "submit" }, "Suggest clips");
  return el("form", { class: "card", "aria-label": "Clips for social media", onsubmit: async (event) => {
    event.preventDefault();
    const mine = film;
    button.disabled = true;
    list.replaceChildren(el("p", { class: "note" }, "Comparing every part of the video…"));
    let data;
    try {
      data = await api(`/api/highlights?${new URLSearchParams({ id: mine.item.content_id, about: about.value.trim() })}`);
    } catch (error) { data = { ready: false, reason: error.message }; }
    button.disabled = false;
    if (film !== mine) return;
    mine.ideas = data.ready ? data.suggestions : [];
    list.replaceChildren(...(data.ready ? ideas(data, about.value.trim()) : [el("p", { class: "note" }, `Not possible: ${data.reason}.`)]));
    marks();
  } }, el("h3", {}, "Clips for social media"), el("p", { class: "note" }, "Iksha looks for the best parts of 30 to 60 seconds."), about, button, list);
}

function ideas(data, about) {
  const { item } = film;
  const range = ({ start, end }) => { film.cut = [start, end]; film.clip = null; drawSide(); cutChanged(true); playFrom(start, end); };
  const time = (part) => `${minutes(part.start)} to ${minutes(part.end)}`;
  const save = async (event, idea) => {
    const button = event.currentTarget;
    button.disabled = true;
    const mine = film;
    try {
      const saved = await api("/api/clip", clipBody({ content_id: item.content_id, start: idea.start, end: idea.end, labels: ["social media", typed(about)] }));
      button.textContent = "Saved";
      say("Clip saved", () => { button.disabled = false; button.textContent = "Save"; change("/api/clip/remove", { clip_id: saved.clip_id }, "Clip removed"); });
      if (film === mine) fillStage();
    } catch (error) { button.disabled = false; say(error.message); }
  };
  const rest = data.rest.reduce((sum, part) => sum + part.end - part.start, 0);
  return [
    data.suggestions.length ? el("p", { class: "note" }, `${count(data.suggestions.length, "suggestion")}, best first. They are guesses: watch them before you use them.`)
      : el("p", { class: "note" }, "No part of 30 seconds was clear enough. The reasons are below."),
    ...data.suggestions.map((idea) => el("div", { class: "idea" },
      el("button", { type: "button", class: "plain", "aria-label": `Show ${time(idea)}`, onclick: () => range(idea) }, el("span", { class: "pic" }, picture(preview(item.content_id, idea.best))),
        el("span", {}, el("strong", {}, time(idea)), el("span", { class: "note" }, idea.why.join(", ")))),
      el("button", { type: "button", class: "small", "aria-label": `Save ${time(idea)}`, onclick: (event) => save(event, idea) }, "Save"))),
    !data.measured && el("p", { class: "note" }, "Sound and movement were not measured for this video. “Look at videos” on the Review page does that, and the suggestions get better."),
    data.rest.length > 0 && el("details", {}, el("summary", {}, `Everything else (${minutes(rest)})`), data.rest.map((part) => el("div", { class: "line" },
      el("button", { type: "button", class: "plain", onclick: () => range(part) }, time(part), el("span", { class: "note" }, part.text))))),
  ].filter(Boolean);
}

function playFrom(start, end) {
  seek(start);
  if (!film.media) return;
  film.until = end ?? null;
  film.media.play().catch((error) => say(`Playback failed: ${error.message}`));
}

function clipCard() {
  const { clip, item } = film;
  const time = (name, label, edge) => el("label", {}, label, el("input", {
    id: `clip-${name}`, inputmode: "decimal", autocomplete: "off", value: seconds(film.cut[edge]), onchange: (event) => {
      const value = parseTime(event.target.value);
      if (Number.isNaN(value)) { say("Write a time such as 1:23 or 83.5"); event.target.value = seconds(film.cut[edge]); return; }
      setEdge(edge, value);
      cutChanged(true);
    } }));
  const fits = hits.some((hit) => hit.content_id === item.content_id);
  return el("form", { class: "card", "aria-label": clip ? "Change clip" : "New clip", onsubmit: saveClip },
    el("h3", {}, clip ? "Change the clip" : "Save as a clip"),
    el("div", { class: "times" }, time("start", "Start", 0), time("end", "End", 1)),
    el("label", {}, "Labels, separated by commas", el("input", { id: "clip-labels", autocomplete: "off", value: clip ? clip.labels.join(", ") : fits ? typed(words) : "" })),
    el("div", { class: "actions" }, el("button", { type: "submit", class: "main" }, clip ? "Save changes" : "Save clip"),
      film.media && el("button", { type: "button", onclick: () => playFrom(film.cut[0], film.cut[1]) }, "Play it"),
      clip && el("button", { type: "button", onclick: () => { film.clip = null; drawSide(); cutChanged(true); } }, "Cancel")));
}

async function change(path, body, message, undo) {
  const mine = film;
  try {
    const answer = await api(path, body);
    say(message, undo && (() => undo(answer)));
    if (film === mine) { mine.clip = null; await fillStage(); } else render();
  } catch (error) { say(error.message); }
}
const clipBody = (clip) => ({ content_id: clip.content_id, start: clip.start, end: clip.end, labels: clip.labels, note: clip.note || "" });

function saveClip(event) {
  event.preventDefault();
  const { clip, item, cut } = film;
  const labels = document.getElementById("clip-labels").value.split(",");
  change("/api/clip", { clip_id: clip ? clip.clip_id : null, ...clipBody({ content_id: item.content_id, start: clock3(cut[0]), end: clock3(cut[1]), labels, note: clip && clip.note }) },
    "Clip saved", clip ? (() => change("/api/clip", { clip_id: clip.clip_id, ...clipBody(clip) }, "The clip is as before"))
      : ((saved) => change("/api/clip/remove", { clip_id: saved.clip_id }, "Clip removed")));
}
const removeClip = (clip) => change("/api/clip/remove", { clip_id: clip.clip_id }, "Clip removed", () => change("/api/clip", clipBody(clip), "The clip is back"));

function playerKey(event) {
  const own = event.target.closest("button, a, summary, [role=slider]");
  const keys = {
    " ": () => toggle(), ArrowLeft: () => seek(film.now - 5), ArrowRight: () => seek(film.now + 5), m: mute, f: full,
    i: () => { setEdge(0, film.now); cutChanged(true); }, o: () => { setEdge(1, film.now); cutChanged(true); }, n: () => step(1), p: () => step(-1),
  };
  const act = keys[event.key];
  if (!act || !film.item || (!film.length && !["n", "p"].includes(event.key)) || (event.key === " " && own)) return;
  event.preventDefault();
  act();
}
/* Keeps the keyboard inside, as in any window that lies above a page. */
box.addEventListener("keydown", (event) => {
  if (event.key !== "Tab") return;
  const all = [...box.querySelectorAll("button:not(:disabled), input, summary, [tabindex='0']")];
  const last = event.shiftKey ? all[0] : all.at(-1);
  if (document.activeElement === last) { event.preventDefault(); (event.shiftKey ? all.at(-1) : all[0]).focus(); }
});
addEventListener("resize", () => { if (film && film.length && film.item) { measure(); head(); } });
