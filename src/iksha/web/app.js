"use strict";

/* The pages for finding and looking, and the way from one to the next. */

const NAV = [["find", "Find"], ["library", "Library"], ["clips", "Clips"], ["review", "Review"]];
const KIND = { video: "Videos", photo: "Photos", audio: "Sound", "": "Everything" };
const plainQuery = (values) => new URLSearchParams(Object.entries(values).filter(([, value]) => value)).toString();
const typed = (text) => text.split(",").join(" ").trim().slice(0, 60);
const day = (stamp) => (stamp ? clockTime(stamp).slice(0, 10) : "no date");
/* An event without a name is called after its date, which is enough to read once. */
const about = (title, file, ...more) => [!title.startsWith(day(file.taken)) && day(file.taken), file.camera !== "Unknown camera" && file.camera, ...more].filter(Boolean).join(" · ");
const decoded = (part) => decodeURIComponent(part || "");

/* A picture that opens its recording. Moving the mouse across a moment looks through it. */
function tile({ id, path, at, start, end, title, text, tag, wide }) {
  const from = start == null ? "" : `/${clock3(start)}${end > start ? `/${clock3(end)}` : ""}`;
  const pic = el("span", { class: "pic" }, picture(preview(id, at ?? start)),
    around(path) && el("span", { class: "tag left" }, "360°"), tag && el("span", { class: "tag" }, tag));
  const link = el("a", { class: "shot", href: `#recording/${id}${from}`, title: path }, pic,
    el("span", { class: "cap" }, el("strong", {}, title), el("span", {}, text)));
  if (end - start > 1) lookThrough(pic, id, start, end);
  return el("article", { class: wide ? "hit wide" : "hit" }, link);
}

function lookThrough(pic, id, start, end) {
  const COUNT = 5;
  const frames = new Map();
  let now = -1;
  let rest = 0;
  const line = el("span", { class: "scrub" });
  const show = (n) => { for (const [i, img] of frames) img.classList.toggle("on", i === n); };
  pic.append(line);
  pic.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "mouse") return;
    const share = Math.max(0, Math.min(0.999, event.offsetX / pic.clientWidth));
    line.style.transform = `scaleX(${share})`;
    const n = Math.floor(share * COUNT);
    if (n === now) return;
    now = n;
    clearTimeout(rest);
    if (frames.has(n)) return show(n);
    rest = setTimeout(async () => { // Only where the mouse rests, because each picture may come from a slow drive.
      const img = el("img", { class: "frame", alt: "", src: preview(id, start + (end - start) * (n + 0.5) / COUNT) });
      try { await img.decode(); } catch { return; }
      frames.set(n, img);
      pic.querySelector("img").after(img);
      if (now === n) requestAnimationFrame(() => show(n));
    }, 130);
  });
  pic.addEventListener("pointerleave", () => { clearTimeout(rest); now = -1; line.style.transform = "scaleX(0)"; show(-1); });
}

const waiting = (number = 8) => el("div", { class: "grid", "aria-hidden": "true" }, Array.from({ length: number }, () => el("div", { class: "hit wait" }, el("span", { class: "pic" }), el("span", { class: "cap" }))));
const empty = (title, text, ...more) => el("div", { class: "empty" }, el("h2", {}, title), el("p", { class: "muted" }, text), more);

/* ---- Find ---- */

async function find(...parts) {
  const [q = "", kind = "video", camera = "", year = "", folder = ""] = parts.map((part) => (part === undefined ? undefined : decodeURIComponent(part)));
  const values = { q, kind: kind === "all" ? "" : kind, camera, year, folder };
  const submit = () => {
    const field = (id) => document.getElementById(id).value.trim();
    go(`#find/${[field("find-q"), field("find-kind") || "all", field("find-camera"), field("find-year"), field("find-folder")]
      .map(encodeURIComponent).join("/")}`);
  };
  const select = (id, label, items, value) => el("select", { id, "aria-label": label, onchange: submit },
    items.map(([key, text]) => el("option", { value: key, selected: key === value }, text)));
  const form = el("form", { role: "search", onsubmit: (event) => { event.preventDefault(); submit(); } },
    el("div", { id: "ask" }, icon("find"),
      el("input", { id: "find-q", type: "search", "aria-label": "What are you looking for?", placeholder: "group ride from behind in rain", value: q, maxlength: "300", autocomplete: "off" }),
      el("kbd", {}, "/"), el("button", { type: "submit", class: "main" }, "Find")),
    el("div", { class: "actions" }, select("find-kind", "Show", Object.entries(KIND), values.kind),
      select("find-camera", "Camera", [["", "Any camera"], ...(camera ? [[camera, camera]] : [])], camera),
      select("find-year", "Year", [["", "Any year"], ...(year ? [[year, year]] : [])], year),
      el("input", { id: "find-folder", "aria-label": "Folder contains", placeholder: "Folder contains…", value: folder, maxlength: "300", onchange: submit })));
  const seen = el("section", { "aria-label": "Seen in the picture" });
  const named = el("section", { "aria-label": "Found by name, place, date or label" });
  const asked = q || camera || year || folder;
  findPictures(values, seen);
  findNames(values, named, form, asked);
  return [el("h2", { class: "title" }, "Find a moment"), form, el("div", { id: "card" }), seen, named];
}

/* The pictures come after the names, because the model may need some seconds to start. */
async function findPictures(values, place) {
  if (values.q) place.replaceChildren(el("h3", {}, "Seen in the picture"), waiting());
  let data;
  try {
    data = await api(`/api/find/pictures?${plainQuery(values)}`);
  } catch (error) { data = { ready: true, moments: [], seen: 0, reason: error.message }; }
  const see = el("button", { id: "see", disabled: jobRunning, onclick: (event) => askLook(event, "see") }, "Let Iksha see videos");
  const leaves = data.destination && data.destination !== "this computer" && `Pictures and words are sent to ${data.destination}. `;
  const { moments } = data;
  place.moments = moments;
  place.words = values.q;
  if (place.isConnected) { hits = moments; words = values.q; }
  place.replaceChildren(...[
    el("div", { class: "heading" }, el("h3", {}, moments.length ? `${count(moments.length, "moment")}, best first` : "Seen in the picture"),
      data.ready && el("div", { class: "actions" }, el("span", { class: "note" }, leaves, `${count(data.seen, "video")} seen so far.`), see)),
    !data.ready && el("p", { class: "note" }, `Not possible yet: ${data.reason}. The search by names, places and labels works without it.`),
    data.processor && el("p", { class: "note" }, "The processor does this work, not a graphics card. Looking at videos takes several times longer that way."),
    data.ready && data.reason && el("p", {}, data.reason),
    moments.length > 0 && grow(el("div", { class: "grid" }), moments, (hit, i) => saving(tile({
      id: hit.content_id, path: hit.file.path, at: hit.best, start: hit.start, end: hit.end, title: hit.file.event, text: about(hit.file.event, hit.file) || fileName(hit.file.path),
      tag: `${minutes(hit.start)} to ${minutes(hit.end)}`, wide: !i && moments.length > 4,
    }), hit, values.q)),
    moments.length > 0 && el("p", { class: "note" }, "The model always names something, even if nothing really fits. The times are estimates. Describe the whole scene: “cycling in the rain” works better than “rain”."),
    data.ready && values.q && data.seen > 0 && !moments.length && !data.reason && el("p", {}, "Nothing in this selection was seen yet."),
  ].filter(Boolean));
}

/* A small button that saves the moment without opening it. */
function saving(node, hit, label) {
  if (hit.end <= hit.start) return node;
  node.append(el("button", {
    class: "icon add glassy", title: "Save as clip", "aria-label": `Save ${minutes(hit.start)} to ${minutes(hit.end)} of ${fileName(hit.file.path)} as a clip`,
    onclick: async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const { clip_id: id } = await api("/api/clip", { content_id: hit.content_id, start: clock3(hit.start), end: clock3(hit.end), labels: [typed(label)] });
        button.replaceChildren(icon("review"));
        say("Clip saved", async () => {
          try { await api("/api/clip/remove", { clip_id: id }); button.disabled = false; button.replaceChildren(icon("plus")); } catch (error) { say(error.message); }
        });
      } catch (error) { button.disabled = false; say(error.message); }
    },
  }, icon("plus")));
  return node;
}

async function findNames(values, place, form, asked) {
  place.replaceChildren(waiting(4)); // After a start, the first answer takes some seconds for a large library.
  let data;
  try {
    data = await api(`/api/find?${plainQuery(values)}`);
  } catch (error) { place.replaceChildren(el("p", {}, error.message)); return; }
  for (const [id, names, value] of [["#find-camera", data.cameras, values.camera], ["#find-year", data.years, values.year]]) {
    form.querySelector(id).append(...names.filter((name) => name !== value).map((name) => el("option", { value: name }, name)));
  }
  if (!asked) return newest(place);
  const files = (file) => tile({ id: file.content_id, path: file.path, title: fileName(file.path), text: about(file.event, file, file.event, file.copies > 1 && `${file.copies} copies`) });
  const some = data.total + data.clips.length > 0;
  place.replaceChildren(...[
    el("h3", {}, some ? `${count(data.total, "file")} found by name, place, date or label` : "Found by name, place, date or label"),
    data.missing.length > 0 && el("p", { class: "note" }, `Not found anywhere: ${data.missing.join(", ")}.`),
    data.partial && some && el("p", { class: "note" }, "No file has all of the words. These have most of them."),
    data.clips.length > 0 && el("h4", {}, "Your clips"),
    data.clips.length > 0 && el("div", { class: "grid" }, data.clips.map((clip) => tile({
      id: clip.content_id, path: clip.file.path, start: clip.start, end: clip.end, title: clip.labels.join(", ") || "no label", text: `${day(clip.file.taken)} · ${clip.file.event}`, tag: `${minutes(clip.start)} to ${minutes(clip.end)}`,
    }))),
    data.files.length > 0 && data.clips.length > 0 && el("h4", {}, "Files"),
    data.files.length > 0 && grow(el("div", { class: "grid" }), data.files, files, 24),
    data.total > data.files.length && el("p", { class: "note" }, `Showing the newest ${data.files.length}. Add a word or a filter to narrow it down.`),
    !some && el("p", {}, "No names, places or labels fit. Try fewer words, or show everything instead of videos only."),
  ].filter(Boolean));
}

/* Before the first search: the newest events, or how to begin. */
async function newest(place) {
  const { events } = await api("/api/library").catch(() => ({ events: [] }));
  if (events.length) {
    const last = events.filter((event) => event.from).sort((a, b) => b.from.localeCompare(a.from)).slice(0, 8);
    place.replaceChildren(el("h3", {}, "Newest in your library"), el("div", { class: "grid events" }, last.map(eventTile)));
    return;
  }
  const { roots } = await api("/api/overview").catch(() => ({ roots: [0] }));
  place.replaceChildren(roots.length ? el("p", {}, "Press “Read dates” on the Sources page. Then your videos can be found here.")
    : empty("Choose the folder with your videos", "Iksha only reads it. Nothing is moved, changed or sent anywhere.",
      el("a", { class: "button main", href: "#overview", onclick: () => { adding = true; } }, "Choose a folder")));
}

/* ---- Library ---- */

function eventTile(event) {
  return el("a", { class: "event", href: eventLink(event.year, event.event) },
    el("span", { class: `trio n${event.samples.length}` }, event.samples.map((id) => picture(preview(id)))),
    el("span", { class: "cap" }, el("strong", {}, event.event),
      el("span", {}, [event.from && !event.event.startsWith(day(event.from)) && day(event.from), count(event.files, "file"), Object.keys(event.cameras).filter((name) => name !== "Unknown camera").join(", ")].filter(Boolean).join(" · "))));
}

async function library(chosen = "", lens = "") {
  const data = await api("/api/library");
  const [only, camera] = [decoded(chosen), decoded(lens)];
  const years = [...new Set(data.events.map((event) => event.year))]
    .sort((a, b) => (a === "Unclassified") - (b === "Unclassified") || b.localeCompare(a));
  const cameras = [...new Set(data.events.flatMap((event) => Object.keys(event.cameras)))].sort();
  const link = (year, name) => `#library/${encodeURIComponent(year)}/${encodeURIComponent(name)}`;
  const plan = data.if_moved;
  const facts = [
    data.corrections.length > 0 && table("Corrected camera clocks", [["Camera"], ["Applies to"], ["Times shown"], [""]],
      data.corrections.map((item) => el("tr", {},
        el("td", { class: "path" }, item.camera),
        el("td", {}, item.first ? `Camera times ${clockTime(item.first)} to ${clockTime(item.last)}` : "Every file"),
        el("td", {}, item.seconds ? difference(item.seconds) : "as written"),
        el("td", {}, el("button", {
          "aria-label": `Remove correction ${item.correction_id} of ${item.camera}`,
          onclick: () => act("/api/clock/remove", { correction_id: item.correction_id }, "Correction removed"),
        }, "Remove"))))),
    el("h3", {}, "If you moved files into this layout"),
    el("ul", {},
      el("li", {}, `${count(plan.name_collisions, "name")} would be used by more than one file`),
      el("li", {}, `${count(plan.without_date, "file")} without a capture date, ${plan.without_camera} without a camera`),
      el("li", {}, `${count(plan.time_zone_unknown, "file")} with an unknown time zone`),
      el("li", {}, `${count(plan.editor_project_count, "editing project")} could lose track of media`)),
    plan.collisions.length > 0 && table("Names used more than once", [["Virtual path"], ["Files", "number"]],
      plan.collisions.map((item) => el("tr", {}, el("td", { class: "path" }, item.target), el("td", { class: "number" }, item.files)))),
    plan.editor_projects.length > 0 && table("Editing projects", [["File"], ["Program"]], plan.editor_projects.map(
      (item) => el("tr", {}, el("td", { class: "path" }, item.path), el("td", {}, item.program)))),
  ];
  return [
    el("div", { class: "heading" }, el("h2", { class: "title" }, "Library"),
      cameras.length > 1 && el("select", { id: "lens", "aria-label": "Camera", onchange: (event) => go(link(only, event.target.value)) },
        [["", "Any camera"], ...cameras.map((name) => [name, name])].map(([value, text]) => el("option", { value, selected: value === camera }, text)))),
    years.length > 1 && el("div", { class: "actions pills" }, ["", ...years].map((year) => el("a", {
      class: "button", href: link(year, camera), "aria-current": year === only ? "true" : null,
    }, year || "All years"))),
    data.not_analysed > 0 && el("p", { class: "note" }, `${count(data.not_analysed, "media file")} not analysed yet and not shown. Press “Read dates” on the Sources page.`),
    !years.length && empty("Nothing here yet", "Add a folder on the Sources page and press “Read dates”.", el("a", { class: "button main", href: "#overview" }, "Open Sources")),
    years.filter((year) => !only || year === only).map((year) => {
      const events = data.events.filter((event) => event.year === year && (!camera || camera in event.cameras)).sort((a, b) => (b.from || "").localeCompare(a.from || ""));
      return events.length > 0 && el("section", { class: "year" }, el("h3", {}, year), grow(el("div", { class: "grid events" }), events, eventTile, 24));
    }),
    years.length > 0 && el("details", {}, el("summary", {}, "About dates, names and projects"), facts.filter(Boolean)),
  ];
}

const KNOWN = { video: "Video", photo: "Photo", raw: "RAW photo", audio: "Sound" };
async function eventPage(year, name, lens = "") {
  const where = { year: decoded(year), event: decoded(name) };
  const data = await api(`/api/library/event?${new URLSearchParams(where)}`);
  const camera = decoded(lens);
  const cameras = [...new Set(data.items.map((item) => item.camera))];
  const shown = data.items.filter((item) => !camera || item.camera === camera);
  const here = eventLink(where.year, where.event);
  return [
    el("p", {}, el("a", { href: "#library" }, "Library"), ` / ${data.year}`),
    el("div", { class: "heading" }, el("h2", { class: "title path" }, data.event),
      data.items.some((item) => item.kind === "video") && el("a", { class: "button", href: `#ideas/${year}/${name}` }, "Suggest clips")),
    cameras.length > 1 && el("div", { class: "actions pills" }, ["", ...cameras].map((one) => el("a", {
      class: "button", href: one ? `${here}/${encodeURIComponent(one)}` : here, "aria-current": one === camera ? "true" : null,
    }, one || "All cameras"))),
    data.files > data.items.length && el("p", { class: "note" }, `Showing the first ${data.items.length} of ${data.files} files.`),
    grow(el("div", { class: "grid" }), shown, (item) => tile({
      id: item.content_id, path: item.name, title: item.name, text: [item.taken ? clockTime(item.taken).slice(11, 16) : "no time", KNOWN[item.kind], item.copies > 1 && `${item.copies} copies`].filter(Boolean).join(" · "),
    })),
    el("details", {}, el("summary", {}, "Name, camera clocks and dates"),
      el("form", {
        class: "actions", onsubmit: async (event) => {
          event.preventDefault();
          try {
            await api("/api/library/name", { ...where, name: event.target.elements.name.value });
            go("#library");
          } catch (error) { say(error.message); }
        },
      }, el("label", { for: "event-name" }, "Event name"), el("input", { id: "event-name", name: "name", value: data.event }),
      el("button", { type: "submit" }, "Save name")),
      cameras.map((one) => [data.items.some((item) => item.camera === one && item.written) && el("p", { class: "clock-link" },
        el("a", { href: `#clock/${year}/${name}/${encodeURIComponent(one)}` }, `Fix clock of ${one}`)),
      table(one, [["Name"], ["Taken"], ["Date from"], ["Copies", "number"]],
        data.items.filter((item) => item.camera === one).map((item) => el("tr", {},
          el("td", { class: "path" }, el("a", { href: `#recording/${item.content_id}` }, item.name)),
          el("td", {}, item.taken ? `${clockTime(item.taken)} ${item.time_zone || "(time zone unknown)"}` : "Unknown"),
          el("td", {}, item.date_source || "", item.correction !== 0 && el("div", { class: "muted" }, `corrected, camera wrote ${clockTime(item.written)}`)),
          el("td", { class: "number" }, item.copies))))]).flat().filter(Boolean)),
  ];
}

/* ---- Suggested clips of an event ---- */

async function ideasPage(year, name, about = "") {
  const { events } = await api("/api/library");
  const newest = events.filter((event) => event.from).sort((a, b) => b.from.localeCompare(a.from));
  const one = year ? { year: decoded(year), event: decoded(name) } : newest[0];
  if (!one) return [el("h2", { class: "title" }, "Suggested clips"), empty("Nothing here yet", "Add a folder on the Sources page and press “Read dates”.", el("a", { class: "button main", href: "#overview" }, "Open Sources"))];
  const link = (event, words) => `#ideas/${encodeURIComponent(event.year)}/${encodeURIComponent(event.event)}${words ? `/${encodeURIComponent(words)}` : ""}`;
  const picked = newest.findIndex((event) => event.year === one.year && event.event === one.event);
  const field = el("input", { id: "ideas-words", "aria-label": "What should the clips show?", value: decoded(about), placeholder: "Anything good, or for example: fast descent", maxlength: "300", autocomplete: "off" });
  const place = el("section", { "aria-label": "Suggestions" });
  findIdeas(one, decoded(about), place);
  return [
    el("p", {}, el("a", { href: eventLink(one.year, one.event) }, one.event)),
    el("h2", { class: "title" }, "Suggested clips"),
    el("p", { class: "note" }, "The best parts of 30 to 60 seconds from all videos of one event, for social media. Nothing is saved until you save it."),
    el("form", { class: "actions", onsubmit: (event) => { event.preventDefault(); go(link(one, field.value.trim())); } },
      el("select", { id: "ideas-event", "aria-label": "Event", onchange: (event) => go(link(newest[event.target.value], field.value.trim())) },
        picked < 0 && el("option", { value: "", selected: true }, one.event), newest.map((event, i) => el("option", { value: i, selected: i === picked }, event.event))),
      field, el("button", { type: "submit", class: "main" }, "Suggest clips")),
    place,
  ];
}

async function findIdeas(one, about, place) {
  place.replaceChildren(waiting());
  let data;
  try {
    data = await api(`/api/highlights/event?${new URLSearchParams({ year: one.year, event: one.event, about })}`);
  } catch (error) { data = { ready: false, reason: error.message }; }
  if (!data.ready) { place.replaceChildren(el("p", { class: "note" }, `Not possible: ${data.reason}.`)); return; }
  const { suggestions, rest, unseen, names } = data;
  const time = (part) => `${minutes(part.start)} to ${minutes(part.end)}`;
  const reasons = new Map();
  for (const part of rest) reasons.set(part.text, (reasons.get(part.text) || 0) + part.end - part.start);
  place.replaceChildren(...[
    el("h3", {}, suggestions.length ? `${count(suggestions.length, "suggestion")} from ${count(data.videos, "video")}, best first` : "No suggestions"),
    el("p", { class: "note" }, suggestions.length ? "They are guesses: watch them before you use them."
      : "No part of 30 seconds was clear enough, or the videos are shorter than that. The reasons are below."),
    suggestions.length > 0 && el("div", { class: "grid" }, suggestions.map((idea, i) => saving(tile({
      id: idea.content_id, path: names[idea.content_id], at: idea.best, start: idea.start, end: idea.end, title: names[idea.content_id], text: idea.why.join(", "), tag: time(idea), wide: !i && suggestions.length > 4,
    }), { ...idea, file: { path: names[idea.content_id] } }, "social media"))),
    unseen.length > 0 && el("p", { class: "note" }, `${count(unseen.length, "video")} of this event not seen yet, so nothing is suggested from there. Press “Let Iksha see videos” on the Find page.`),
    !data.measured && data.duration > 0 && el("p", { class: "note" }, "Sound and movement were not measured for every video. “Look at videos” on the Review page does that, and the suggestions get better."),
    rest.length > 0 && el("details", {}, el("summary", {}, `Everything else (${minutes(rest.reduce((sum, part) => sum + part.end - part.start, 0))})`),
      el("ul", {}, [...reasons].sort((a, b) => b[1] - a[1]).map(([text, long]) => el("li", {}, `${minutes(long)} ${text}`))),
      grow(el("div", {}), rest, (part) => el("p", { class: "line" }, el("a", { href: `#recording/${part.content_id}/${clock3(part.start)}/${clock3(part.end)}` }, time(part)),
        el("span", { class: "note path" }, `${names[part.content_id]}: ${part.text}`)))),
  ].filter(Boolean));
}

/* ---- Clips ---- */

const SOURCE = {
  missing: "The recording is missing", unidentified: "The file changed. Press “Read dates” on the Sources page",
  replaced: "The file was replaced. Check it before you link this clip to the new version",
};

async function clipList(label) {
  const chosen = decoded(label);
  const data = await api(`/api/clips${chosen ? `?label=${encodeURIComponent(chosen)}` : ""}`);
  const ready = data.items.filter((clip) => clip.source.state === "ready").map((clip) => clip.clip_id);
  return [
    el("div", { class: "heading" }, el("h2", { class: "title" }, "Clips"), el("div", { class: "actions" }, el("a", { class: "button", href: "#ideas" }, "Suggest clips"),
      ready.length > 0 && el("button", { class: "main", disabled: jobRunning, onclick: () => askExport(ready) }, `Save ${ready.length === 1 ? "it" : `all ${ready.length}`} as video files`))),
    el("div", { id: "card" }),
    data.labels.length > 0 && el("div", { class: "actions pills" }, el("a", { class: "button", href: "#clips", "aria-current": chosen ? null : "true" }, "All"), data.labels.map((entry) => el("a", {
      class: "button", href: `#clips/${encodeURIComponent(entry.label)}`, "aria-current": entry.label === chosen ? "true" : null,
    }, entry.label, el("span", { class: "muted" }, entry.clips)))),
    data.items.length ? grow(el("div", { class: "grid" }), data.items, (clip) => {
      const title = clip.labels.join(", ") || "no label";
      if (clip.source.state === "ready") {
        const card = tile({ id: clip.content_id, path: clip.source.path, start: clip.start, end: clip.end, title, text: fileName(clip.source.path), tag: `${minutes(clip.start)} to ${minutes(clip.end)}` });
        card.append(el("button", { class: "icon add glassy", title: "Save as video file", "aria-label": `Save ${title} as a video file`, disabled: jobRunning, onclick: () => { askExport([clip.clip_id]).catch((error) => say(error.message)); scrollTo({ top: 0, behavior: "smooth" }); } }, icon("save")));
        return card;
      }
      return el("article", { class: "hit" }, el("span", { class: "pic" }), el("span", { class: "cap" }, el("strong", {}, title), el("span", {}, fileName(clip.source.path))),
        el("p", { class: "note" }, `${SOURCE[clip.source.state]}.`), clip.source.state === "replaced" && el("button", {
          class: "small", onclick: () => act("/api/clip/relink", { clip_id: clip.clip_id }, "Clip linked to the new version"),
        }, "Link to new version"));
    }) : empty("No clips yet", "Open a moment, set its start and end, and save it.", el("a", { class: "button main", href: "#find" }, "Find a moment")),
  ];
}

/* ---- Review ---- */

const SOUND = { none: "no sound was recorded", quiet: "very quiet", heard: "there is sound, so listen first", unknown: "the sound could not be checked" };
const LEVELS = {
  1: "Without much sound. It may have been recorded by accident.", 2: "There is sound. Someone may be talking, so listen before you decide.",
  3: "Only a part of the video. The rest looks normal, so it is probably worth keeping.",
};
const JUDGE = [["keep", "Worth keeping", "K"], ["discard", "Not needed", "N"], ["unsure", "Not sure", "U"]];
let queue = [];
let past = [];

function reasons(item) {
  return el("ul", { class: "reasons" }, item.findings.map((found) => el("li", {},
    el("a", { href: `#recording/${item.content_id}/${clock3(found.start)}/${clock3(found.end)}` }, `${minutes(found.start)} to ${minutes(found.end)}`),
    `: ${found.text}, ${SOUND[found.sound]}`)));
}

/* One video at a time. The next one appears at once, and the answer is saved behind it. */
function drawCard(place, left) {
  const item = queue[0];
  if (!item) { place.replaceChildren(empty("All looked at", "You decided on every video in this list. Nothing was deleted.", past.length > 0 && el("button", { onclick: takeBack }, "Undo the last one"))); return; }
  for (const next of queue.slice(1, 3)) new Image().src = preview(next.content_id);
  place.replaceChildren(el("article", { class: "judge", "aria-label": fileName(item.path) },
    el("a", { class: "shot", href: `#recording/${item.content_id}`, title: "Open" }, el("span", { class: "pic" }, picture(preview(item.content_id)), el("span", { class: "tag" }, minutes(item.duration)))),
    el("div", {}, el("p", { class: "note" }, `${left.toLocaleString()} to review`), el("h3", { class: "path" }, fileName(item.path)),
      el("p", { class: "note path" }, `${size(item.size)}${item.copies > 1 ? `, ${item.copies} copies` : ""}. ${item.path}`),
      reasons(item), el("p", { class: "note" }, LEVELS[item.level]),
      el("div", { class: "choices" }, JUDGE.map(([value, text, key], i) => el("button", { class: i ? null : "main", "data-judge": value, onclick: () => decide(value) }, text, el("kbd", {}, key)))),
      el("p", { class: "note" }, "This only saves your decision. ", el("kbd", {}, "Z"), " takes it back."))));
}
const post = (item, decision) => api("/api/judge", { content_id: item.content_id, decision }).catch((error) => say(`Not saved: ${error.message}`));
function decide(value) {
  const item = queue.shift();
  const place = document.getElementById("one");
  if (!item || !place) return;
  past.push(item);
  place.left -= 1;
  const saved = post(item, value);
  say(`${JUDGE.find(([name]) => name === value)[1]}: ${fileName(item.path)}`, takeBack);
  if (queue.length || place.left <= 0) move(() => drawCard(place, place.left)); else saved.then(() => render());
}
function takeBack() {
  const item = past.pop();
  const place = document.getElementById("one");
  if (!item) return;
  const saved = post(item, null);
  say("");
  if (!place) { saved.then(() => render()); return; }
  queue.unshift(item);
  place.left += 1;
  move(() => drawCard(place, place.left));
}

async function review(shown = "open") {
  const data = await api(`/api/suggestions?view=${encodeURIComponent(shown)}`);
  const { counts } = data;
  const one = el("div", { id: "one" });
  if (shown === "open") { queue = data.items; past = []; one.left = data.total; if (queue.length) drawCard(one, data.total); }
  return [
    el("div", { class: "heading" }, el("h2", { class: "title" }, "Review"),
      el("div", { class: "actions" }, el("button", { disabled: jobRunning || !counts.videos, onclick: askLook }, "Look at videos"))),
    el("div", { id: "card" }),
    el("div", { class: "actions pills" }, [["open", "To review"], ...JUDGE].map(([value, text]) => el("a", {
      class: "button", href: value === "open" ? "#review" : `#review/${value}`, "aria-current": value === shown ? "true" : null,
    }, text, el("span", { class: "muted" }, data.views[value].toLocaleString())))),
    el("p", { class: "note" }, `These are only hints: a dark or still video can still matter to you. Looked at ${counts.looked.toLocaleString()}, not yet ${counts.waiting.toLocaleString()}, could not be read ${counts.failed.toLocaleString()}.`),
    shown === "open" ? one : grow(el("div", {}), data.items, (item) => el("article", { class: "decided", "aria-label": fileName(item.path) },
      tile({ id: item.content_id, path: item.path, title: fileName(item.path), text: `${size(item.size)}, ${minutes(item.duration)}` }),
      el("div", {}, reasons(item), el("button", { class: "small", "aria-label": `Decide again: ${fileName(item.path)}`, onclick: () => act("/api/judge", { content_id: item.content_id, decision: null }, "It is on the list again") }, "Decide again")))),
    data.total > data.items.length && shown !== "open" && el("p", { class: "note" }, `Showing the first ${data.items.length} of ${data.total.toLocaleString()}.`),
    !data.items.length && (shown !== "open" ? el("p", {}, "No videos in this view.")
      : counts.looked ? empty("Nothing to check", "The videos that Iksha has looked at seem fine.")
        : empty("Find dark, blurry and still videos", "Iksha measures each video. Press “Look at videos” to begin. Nothing is deleted.")),
    data.judged.length > 0 && el("details", {}, el("summary", {}, "How well the hints fit your decisions"), table("Your decisions for each hint", [["Hint"], ...JUDGE.map(([, text]) => [text, "number"])],
      data.judged.map((row) => el("tr", {}, el("td", {}, row.text), JUDGE.map(([value]) => el("td", { class: "number" }, row[value])))))),
  ];
}

/* ---- Light and dark ---- */

const THEMES = { auto: "Like the computer", light: "Light", dark: "Dark" };
const theme = () => document.documentElement.dataset.theme || "auto";
function setTheme(name) {
  if (name === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.dataset.theme = name;
  document.cookie = `iksha_theme=${name}; SameSite=Strict; Path=/; Max-Age=${name === "auto" ? 0 : 31536000}`;
  const button = document.getElementById("theme");
  button.replaceChildren(icon(name));
  button.title = `Theme: ${THEMES[name].toLowerCase()}`;
  button.setAttribute("aria-label", button.title);
}

/* ---- From page to page ---- */

const PAGES = { find, review, library, event: eventPage, clock, duplicates, folder, recordings, clips: clipList, ideas: ideasPage, overview };
const SECTION = { ideas: "clips", event: "library", clock: "library", folder: "overview", duplicates: "overview", recordings: "overview" };
const kept = new Map(); // Pages that were open before, ready to be shown again at the same place.
let route = null; // The address of the page below an open recording.
let request = 0;
let inside = false; // The recording was opened from a page, so "back" leads there.
let opener = null; // The picture that was clicked.
let running = null;

const pageName = () => (route || "#find").slice(1).split("/")[0];
const calm = matchMedia("(prefers-reduced-motion: reduce)");

/* Every change of the page goes through here. A new click ends the movement before it at once. */
function move(change) {
  if (running) running.skipTransition();
  if (!document.startViewTransition || calm.matches || document.hidden) { change(); return Promise.resolve(); }
  const mine = running = document.startViewTransition(change);
  mine.ready.catch(() => {});
  mine.finished.catch(() => {}).then(() => { if (running === mine) running = null; });
  return mine.updateCallbackDone;
}

function go(hash) { if (location.hash === hash) render(); else location.hash = hash; }

function spot() {
  const name = SECTION[pageName()] || pageName();
  const mark = document.getElementById("spot");
  let current = null;
  for (const link of document.querySelectorAll("nav a, #sources")) {
    if (link.hash === `#${name}`) { link.setAttribute("aria-current", "page"); current = link; } else link.removeAttribute("aria-current");
  }
  mark.hidden = !current || current.id === "sources";
  if (mark.hidden) return;
  mark.style.width = `${current.offsetWidth}px`;
  mark.style.transform = `translateX(${current.offsetLeft}px)`;
}

/* The light behind the glass takes its colours from the first picture of the page. */
const dot = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
main.addEventListener("load", (event) => {
  const page = kept.get(route);
  if (!page || page.tint || event.target.tagName !== "IMG") return;
  dot.canvas.width = 2;
  dot.canvas.height = 1;
  dot.drawImage(event.target, 0, 0, 2, 1);
  const [r, g, b, , r2, g2, b2] = dot.getImageData(0, 0, 2, 1).data;
  page.tint = [`rgb(${r} ${g} ${b})`, `rgb(${r2} ${g2} ${b2})`];
  tint(page);
}, true);
function tint(page) {
  const air = document.getElementById("air");
  air.classList.toggle("on", Boolean(page.tint));
  if (page.tint) { air.style.setProperty("--a", page.tint[0]); air.style.setProperty("--b", page.tint[1]); }
}

function put(page, y) {
  main.replaceChildren(page.node);
  scrollTo(0, y);
  tint(page);
  const seen = page.node.querySelector("[aria-label='Seen in the picture']");
  if (seen && seen.moments) { hits = seen.moments; words = seen.words; }
}

async function showPage(hash, again) {
  const mine = ++request;
  const [name, ...parts] = hash.slice(1).split("/");
  clearTimeout(timer);
  if (!again && kept.has(route)) kept.get(route).y = scrollY;
  route = hash;
  if (!again) openWork(false);
  spot();
  const old = kept.get(hash);
  if (old && !again) {
    kept.delete(hash); // Puts it at the end of the order.
    kept.set(hash, old);
    await move(() => put(old, old.y));
    if (old.edits === edits && name !== "overview" || mine !== request) return;
    again = true; // Something changed since. It is built again, and shown as it was until then.
  }
  const stamp = edits;
  const slow = again ? 0 : setTimeout(() => { if (mine === request) move(() => { main.replaceChildren(el("section", {}, waiting())); scrollTo(0, 0); }); }, 250);
  let content;
  try {
    content = await (PAGES[name] || find)(...parts);
  } catch (error) {
    if (mine === request) {
      if (again) say(error.message);
      else main.replaceChildren(empty("This page could not be loaded", error.message, el("button", { onclick: () => render() }, "Try again")));
    }
    return;
  } finally { clearTimeout(slow); }
  if (mine !== request) return;
  const page = { node: el("section", {}, content.flat()), edits: stamp, y: 0, tint: again && old ? old.tint : null };
  kept.set(hash, page);
  if (kept.size > 12) kept.delete(kept.keys().next().value);
  if (!again) return move(() => put(page, 0));
  const active = document.activeElement;
  const key = main !== active && main.contains(active) ? focusKey(active) : null;
  const open = [...main.querySelectorAll("details")].map((node) => node.open);
  page.node.querySelectorAll("details").forEach((node, i) => { node.open = Boolean(open[i]); });
  put(page, scrollY);
  if (key) ([...main.querySelectorAll("a, button, select, input")].find((node) => focusKey(node) === key) || main).focus({ preventScroll: true });
}

const focusKey = (node) => node.id || node.getAttribute("aria-label") || node.textContent;
/* Builds the open page again, for example after a change. */
const render = () => showPage(route || "#find", true);

async function act(path, body, message) {
  try {
    await api(path, body);
    await render();
    say(message);
  } catch (error) { say(error.message); }
}

/* ---- Opening and closing a recording ---- */

const shared = (node, name) => { if (node) node.style.viewTransitionName = name; };

async function openRecording(hash) {
  const [, id, start, end] = hash.slice(1).split("/");
  const link = opener || main.querySelector(`a.shot[href="${CSS.escape(hash)}"]`);
  const pic = link && link.querySelector(".pic");
  const known = pic && pic.querySelector("img");
  const still = known && known.complete && known.naturalWidth && !known.hidden ? known.cloneNode() : el("img", { alt: "", src: preview(id), onerror: noPicture });
  still.className = "still in";
  const change = () => { closeStage(); shared(pic, ""); openStage(id, still); box.focus({ preventScroll: true }); };
  opener = null;
  if (film || !pic) change(); else { shared(pic, "shot"); await move(change); }
  if (film && film.id === id) fillStage(Number(start) || 0, Number(end) || 0);
}

function leave() { if (inside) history.back(); else location.hash = route || "#find"; }

async function closeRecording(hash) {
  const back = film && [...main.querySelectorAll("a.shot")].find((node) => node.getAttribute("href").split("/")[1] === film.id && (node.dataset.last || node.getAttribute("href") === last))
    || main.querySelector(`a.shot[href^="#recording/${film && film.id}"]`);
  const pic = back && back.querySelector(".pic");
  const area = pic && pic.getBoundingClientRect();
  const near = area && area.bottom > 0 && area.top < innerHeight;
  inside = false;
  const stale = kept.get(hash)?.edits !== edits;
  await move(() => { closeStage(); if (near) shared(pic, "shot"); });
  if (back) back.focus({ preventScroll: true });
  const clear = () => shared(pic, "");
  running ? running.finished.then(clear, clear) : clear();
  if (stale && !/^#(find|ideas)/.test(location.hash)) render(); // A search stays as it was. Its results do not change.
}

function step(by) {
  const at = neighbours.indexOf(location.hash);
  if (neighbours.length < 2) return;
  const next = neighbours[(Math.max(at, 0) + by + neighbours.length) % neighbours.length];
  location.replace(next); // So that "back" still leads to the list.
}

let last = "";
async function follow() {
  const hash = location.hash.length > 1 ? location.hash : "#find";
  if (hash.startsWith("#recording/")) {
    if (route === null) await showPage("#find");
    last = hash;
    return openRecording(hash);
  }
  if (film) { await closeRecording(hash); if (hash === route) return; }
  await showPage(hash);
  if (!["INPUT", "SELECT"].includes(document.activeElement?.tagName)) main.focus({ preventScroll: true });
}

main.addEventListener("click", (event) => {
  const link = event.target.closest('a[href^="#recording/"]');
  if (!link || event.metaKey || event.ctrlKey || event.shiftKey) return;
  inside = true;
  opener = link.classList.contains("shot") ? link : null;
  const list = link.closest(".grid");
  neighbours = list ? [...list.querySelectorAll("a.shot")].map((node) => node.getAttribute("href")) : [];
});

/* ---- Keys, and a menu that goes anywhere ---- */

const menu = document.getElementById("menu");
let before = null;
function openMenu() {
  before = document.activeElement;
  const input = el("input", { "aria-label": "Go to or search", placeholder: "Search, or go to…", autocomplete: "off", oninput: () => list() });
  const rows = el("div", {});
  const close = () => { menu.hidden = true; menu.replaceChildren(); };
  const places = [...NAV.map(([name, text]) => [text, "Page", () => go(`#${name}`)]), ["Sources", "Page", () => go("#overview")], ["Suggested clips", "Page", () => go("#ideas")], ["Duplicates", "Page", () => go("#duplicates")],
    ["All files", "Page", () => go("#recordings")], ...Object.entries(THEMES).map(([name, text]) => [`${text} theme`.replace("computer theme", "computer"), "Look", () => setTheme(name)])];
  let at = 0;
  const list = (from = 0) => {
    const text = input.value.trim();
    const fits = places.filter(([name]) => name.toLowerCase().includes(text.toLowerCase()));
    if (text) fits.push([`Find “${text}”`, "Search", () => go(`#find/${encodeURIComponent(text)}`)]);
    at = (from + fits.length) % fits.length;
    rows.replaceChildren(...fits.map(([name, kind, run], i) => el("button", { class: i === at ? "at" : null, onclick: () => { close(); run(); } }, name, el("span", { class: "note" }, kind))));
  };
  menu.onkeydown = (event) => {
    if (event.key === "Escape") { close(); before?.focus(); } else if (event.key === "ArrowDown") list(at + 1); else if (event.key === "ArrowUp") list(at - 1);
    else if (event.key === "Enter" && event.target === input) rows.querySelector(".at").click(); else return;
    event.preventDefault();
    event.stopPropagation();
  };
  menu.replaceChildren(input, rows);
  menu.hidden = false;
  list();
  input.focus();
}

document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") { event.preventDefault(); if (menu.hidden) openMenu(); return; }
  const typing = ["INPUT", "SELECT", "TEXTAREA"].includes(event.target.tagName);
  if (event.key === "Escape") { if (!document.getElementById("job").hidden) openWork(false); else if (typing) event.target.blur(); else if (film && !document.fullscreenElement) leave(); return; }
  if (typing || event.metaKey || event.ctrlKey || event.altKey) return;
  if (film) return playerKey(event);
  const key = event.key.toLowerCase();
  if (key === "/") {
    event.preventDefault();
    if (pageName() !== "find") go("#find");
    setTimeout(() => document.getElementById("find-q")?.select(), 60);
  } else if (/^[1-4]$/.test(key)) go(`#${NAV[key - 1][0]}`);
  else if (pageName() === "review" && document.getElementById("one")) {
    const choice = JUDGE.find(([, , letter]) => letter.toLowerCase() === key);
    if (choice) decide(choice[0]); else if (key === "z") takeBack();
  }
});
document.addEventListener("pointerdown", (event) => {
  if (!menu.hidden && !menu.contains(event.target)) { menu.hidden = true; menu.replaceChildren(); }
  if (!event.target.closest("#job, #busy")) openWork(false);
});

document.querySelector("nav").append(...NAV.map(([name, text]) => el("a", { href: `#${name}` }, icon(name), text)));
document.getElementById("sources").append(icon("sources"));
document.getElementById("busy").addEventListener("click", () => openWork(document.getElementById("job").hidden));
document.getElementById("theme").addEventListener("click", () => {
  const names = Object.keys(THEMES);
  setTheme(names[(names.indexOf(theme()) + 1) % names.length]);
});
/* A click on the page that is already open goes to its beginning. */
document.querySelector("nav").addEventListener("click", (event) => {
  const link = event.target.closest("a");
  if (link && link.hash === location.hash) { event.preventDefault(); scrollTo({ top: 0, behavior: calm.matches ? "auto" : "smooth" }); }
});
history.scrollRestoration = "manual";
addEventListener("hashchange", follow);
addEventListener("resize", spot);
setTheme(theme());
showJob();
follow();
