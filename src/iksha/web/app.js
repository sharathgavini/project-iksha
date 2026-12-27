"use strict";

const main = document.getElementById("main");
const status = document.getElementById("status");
let view = "open";
let timer = 0;
let request = 0;
let jobTimer = 0;
let jobRunning = false;
let plan = null;
let adding = false;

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

function folderRows(items) {
  return items.map((item) => {
    return el("tr", {},
      el("td", { class: "path" }, el("a", { href: `#folder/${item.dir_id}` }, item.path)),
      el("td", {}, el("span", { class: `state ${item.state}` }, item.state)),
      el("td", { class: "number" }, item.files.toLocaleString()),
      el("td", { class: "number" }, size(item.logical_bytes)),
      el("td", { class: "number" }, `${item.folders_complete} of ${item.folders}`),
      el("td", { class: "number" }, item.without_dates_read.toLocaleString()),
      el("td", {}, time(item.complete_as_of)));
  });
}

const FOLDER_HEADS = [["Folder"], ["State"], ["Files", "number"], ["Size", "number"], ["Folders listed", "number"],
  ["Dates not read yet", "number"], ["Complete as of"]];

const JOBS = { dates: "Reading dates", duplicates: "Checking duplicates", look: "Looking at videos", see: "Learning what videos show",
  hear: "Writing down what people say" };

function duration(value) {
  const minutes = Math.round(value / 60);
  if (minutes < 1) return "less than a minute";
  return minutes < 60 ? `about ${minutes} min` : `about ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

function outcome(job) {
  if (job.state === "failed") return `${JOBS[job.kind]} failed: ${job.error}`;
  if (job.state === "stopped") return `${JOBS[job.kind]} was stopped. Finished work is kept. Start it again to continue.`;
  const { new: fresh, problems, notes } = job.result;
  return [`${JOBS[job.kind]} is finished: ${fresh ? `${count(fresh, "new result")}` : "nothing new to read"}.`,
    problems && `${count(problems, "file")} could not be read or compared. Some may be damaged. If the drive was disconnected, connect it and start again.`,
    ...notes].filter(Boolean).join(" ");
}

/* Shown on every page and updated on its own, so that forms on the page are not disturbed. */
async function showJob() {
  clearTimeout(jobTimer);
  let job;
  try {
    ({ job } = await api("/api/job"));
  } catch (error) {
    if (jobRunning) status.textContent = error.message;
    jobTimer = setTimeout(showJob, 5000);
    return;
  }
  const running = Boolean(job && job.state === "running");
  const ended = jobRunning && !running;
  const started = running && !jobRunning;
  jobRunning = running;
  for (const button of document.querySelectorAll("#see, #hear")) button.disabled = running; // The Find page is not drawn again.
  const box = document.getElementById("job");
  box.hidden = !job;
  if (running) {
    if (!box.querySelector("progress")) {
      box.replaceChildren(el("strong", {}), el("progress", { max: "1", "aria-label": "Progress" }), el("span", {}),
        el("button", { onclick: () => act("/api/job/stop", {}, "Stopping") }, "Stop"));
    }
    const [title, bar, details, stop] = box.children;
    title.textContent = JOBS[job.kind];
    if (job.files) bar.value = job.share; else bar.removeAttribute("value");
    details.textContent = job.stopping ? "Stopping…" : [job.step || "Preparing",
      job.files > 0 && `${job.done.toLocaleString()} of ${job.files.toLocaleString()} files`,
      job.size > 0 && `${size(job.read)} of ${size(job.size)}`, job.size > 0 && job.read > 0 && `${size(Math.round(job.speed))}/s`,
      job.seconds_left != null && `${duration(job.seconds_left)} left`].filter(Boolean).join(", ");
    stop.disabled = job.stopping;
    jobTimer = setTimeout(showJob, 1000);
  } else if (job) {
    box.replaceChildren(el("span", { role: "status" }, outcome(job)),
      el("button", { onclick: () => { box.hidden = true; } }, "Close"));
  }
  if (started && ["", "overview", "review"].includes(location.hash.slice(1))) render(); // The buttons are off while it runs.
  if (ended && ["", "overview", "library", "duplicates", "review"].includes(location.hash.slice(1))) render();
}

async function startJob(kind, more = {}) {
  plan = null;
  await act("/api/job/start", { kind, ...more }, "");
  showJob();
}

/* Cards open in a place of their own (one per page, so that no id exists twice), because loading the whole page again takes seconds for a large library. */
function showCard(card, focus) {
  const slot = document.getElementById("card");
  if (!slot) return; // Another page was opened in the meantime.
  slot.replaceChildren(...(card ? [card] : []));
  if (card) document.getElementById(focus).focus();
}

async function askDuplicates(event) {
  const button = event.currentTarget;
  button.disabled = true;
  adding = false;
  status.textContent = "Working out how much there is to read…";
  try {
    plan = await api("/api/plan");
    status.textContent = "";
    showCard(planCard(), "start-check");
  } catch (error) {
    status.textContent = error.message;
  }
  button.disabled = false;
}

function planCard() {
  const least = plan.sample_bytes + plan.compare_bytes;
  const nothing = !plan.files && !plan.samples && !plan.compare_bytes;
  return el("article", { "aria-label": "Check duplicates" }, el("h3", {}, "Check duplicates"),
    el("p", {}, nothing ? "All files that could have a copy were already checked."
      : `Iksha has to read between ${size(least)} and about ${size(least + 3 * plan.bytes)}, depending on how many copies it finds. `
        + "On a network drive this can take hours. You can stop at any time and continue later."),
    el("p", { class: "note" }, "Files are only read. Nothing is deleted or changed."),
    el("div", { class: "actions" },
      el("button", { id: "start-check", onclick: () => startJob("duplicates") }, nothing ? "Check again" : "Start checking"),
      el("button", { onclick: () => { plan = null; showCard(null); } }, "Cancel")));
}

function addCard() {
  const input = el("input", { id: "folder-path", autocomplete: "off", spellcheck: "false", required: true });
  const say = (text) => { status.textContent = text; };
  const browse = el("button", { type: "button", onclick: async () => {
    browse.disabled = true;
    say("Choose a folder in the window that opens. It may appear behind the browser.");
    try {
      const { path } = await api("/api/folder/choose", {});
      if (path) input.value = path;
      say("");
    } catch (error) { say(error.message); }
    browse.disabled = false;
    input.focus();
  } }, "Browse…");
  return el("article", { "aria-label": "Add a folder" }, el("h3", {}, "Add a folder"),
    el("p", {}, "Iksha lists its photos and videos. They are only read, and stay where they are."),
    el("form", { class: "actions", onsubmit: async (event) => {
      event.preventDefault();
      say("Opening the folder…");
      try {
        await api("/api/folder/add", { path: input.value });
        adding = false;
        await render();
        say("The folder is being scanned. After that, press “Read dates”.");
      } catch (error) { say(error.message); }
    } },
    el("label", { for: input.id }, "Folder"), input, browse, el("button", { type: "submit" }, "Add and scan"),
    el("button", { type: "button", onclick: () => { adding = false; showCard(null); } }, "Cancel")));
}

async function overview() {
  const data = await api("/api/overview");
  const running = data.scans.find((scan) => scan.status === "running" || scan.status === "pending");
  const scan = data.last_scan;
  if (running) timer = setTimeout(render, 1500);
  const issues = scan ? scan.issues.filter((issue) => issue.severity === "error") : [];
  return [
    el("h2", {}, "Overview"),
    figures([["Files", data.inventory.files.toLocaleString()], ["Size", size(data.inventory.logical_bytes)],
      ["Missing files", data.inventory.missing_files.toLocaleString()]]),
    el("div", { class: "actions" },
      running
        ? el("button", { onclick: () => act("/api/pause", { scan_id: running.scan_id }, "Pausing") }, "Pause scan")
        : el("button", {
          disabled: !data.roots.length || jobRunning,
          onclick: () => act("/api/scan", { dir_ids: data.roots.map((root) => root.dir_id) }, "Scan started"),
        }, "Scan all folders again"),
      el("button", { disabled: Boolean(running) || jobRunning, onclick: () => {
        adding = true;
        plan = null;
        showCard(addCard(), "folder-path");
      } }, "Add folder"),
      el("button", { disabled: !data.roots.length || Boolean(running) || jobRunning, onclick: () => startJob("dates") }, "Read dates"),
      el("button", { disabled: !data.roots.length || Boolean(running) || jobRunning, onclick: askDuplicates }, "Check duplicates"),
      running && el("span", {}, `${count(running.folders_done, "folder")} done, ${running.folders_waiting} waiting`)),
    el("div", { id: "card" }, running || jobRunning ? null : adding ? addCard() : plan && planCard()),
    data.roots.length
      ? table("Selected folders", FOLDER_HEADS, folderRows(data.roots))
      : el("p", {}, "No folders yet. Press “Add folder” to choose where your photos and videos are."),
    scan && el("h3", {}, `Last scan: ${scan.status}`),
    scan && el("p", {}, `${count(scan.errors, "error")}, ${count(scan.skipped, "item")} skipped.`),
    issues.length > 0 && table("Problems", [["Path"], ["Reason"]], issues.map((issue) => el("tr", {},
      el("td", { class: "path" }, issue.path), el("td", {}, `${issue.code}: ${issue.detail}`)))),
    data.changes && el("ul", {}, data.changes.scopes.map((scope) => el("li", { class: "path" },
      `${scope.path}: ${Object.entries(scope.counts).map(([name, n]) => `${n} ${name}`).join(", ") || "no changes"}`))),
  ];
}

async function folder(id) {
  const data = await api(`/api/folder?id=${encodeURIComponent(id)}`);
  return [
    el("p", {}, el("a", { href: "#overview" }, "All folders")),
    el("h2", { class: "path" }, data.folder.path),
    table("This folder", FOLDER_HEADS, folderRows([data.folder])),
    data.children.length ? table("Folders inside", FOLDER_HEADS, folderRows(data.children))
      : el("p", {}, "No folders inside."),
  ];
}

const STATUS = {
  "confirmed": "Confirmed copies", "same-digest": "Same digest, not compared yet", "historical": "Seen before, not checked",
  "aliases-only": "Same file under several names", "single-available-copy": "Only one copy is reachable",
};

function copy(group, member) {
  const notes = [
    member.alias_of && `Another name for ${member.alias_of}`,
    member.compared_at ? `Compared ${time(member.compared_at)}` : "Not compared byte by byte",
    member.excluded_because && `Not counted: ${member.excluded_because}`,
  ].filter(Boolean).join(". ");
  const isProtected = (member.excluded_because || "").startsWith("protected");
  return el("li", {},
    el("div", { class: "path" }, member.path, el("br"),
      el("span", { class: `state note ${member.availability}` }, member.availability),
      el("span", { class: "note" }, `. ${notes}`)),
    el("div", { class: "actions" },
      el("button", {
        "aria-pressed": String(member.kept), "aria-label": `Keep ${member.path}`,
        onclick: () => act("/api/decision", {
          content_id: group.content_id, location_id: member.location_id, decision: member.kept ? null : "keep",
        }, "Saved"),
      }, "Keep"),
      el("button", {
        "aria-pressed": String(isProtected), "aria-label": `Protect the folder of ${member.path}`,
        onclick: () => act("/api/protect", { location_id: member.location_id, protect: !isProtected },
          isProtected ? "The folder is no longer protected." : "The whole folder is protected now, with all folders inside it. Its copies no longer count as excess."),
      }, "Protect folder")));
}

function groupCard(group) {
  const name = group.members[0].path;
  const chosen = group.decision && group.decision.value;
  const button = (value, label) => el("button", {
    "aria-pressed": String(chosen === value), "aria-label": `${label}: ${name}`,
    onclick: () => act("/api/decision", { content_id: group.content_id, decision: chosen === value ? null : value }, "Saved"),
  }, label);
  return el("article", { "aria-label": `${STATUS[group.status]}, ${size(group.size)}` },
    el("header", {},
      el("h3", {}, `${STATUS[group.status]} · ${size(group.size)} each`),
      el("strong", {}, `${size(group.excess_bytes)} excess`)),
    group.decision && group.decision.outdated && el("p", { class: "state changed" }, "Copies changed since your decision."),
    group.suggested_keeper && el("p", { class: "path" },
      `Suggested keeper: ${group.suggested_keeper.path} (${group.suggested_keeper.reason})`),
    el("ul", { class: "copies" }, group.members.map((member) => copy(group, member))),
    el("div", { class: "actions" }, button("dismiss", "Dismiss"), button("revisit", "Revisit later"),
      el("span", { class: "note" }, `${group.method}, ${group.algorithm} ${group.digest.slice(0, 12)}`)));
}

function sharedFolders(data) {
  const folder = ({ dir_id: id, name, path, main: rank }) => el("td", { class: "path" }, name, " ",
    rank ? el("strong", { class: "note" }, `main ${rank}`) : id && el("button", {
      class: "small", "aria-label": `Make ${name} a main folder`, title: path,
      onclick: () => act("/api/main", { dir_id: id }, `${name} is a main folder now. Iksha suggests to keep the copies there.`),
    }, "Make main"));
  const result = ([a, b]) => (a.main === b.main ? "Not decided" : `Keep ${(a.main || Infinity) < (b.main || Infinity) ? a.name : b.name}`);
  return [
    data.main_folders.length > 0 && table("Main folders. If a file is in several of them, the first one wins", [["Folder"], [""]],
      data.main_folders.map((item) => el("tr", {}, el("td", { class: "path" }, item.path), el("td", {}, el("button", {
        "aria-label": `Remove main folder ${item.path}`,
        onclick: () => act("/api/main/remove", { id: item.id }, "Removed from the main folders."),
      }, "Remove"))))),
    data.shared_folders.length > 0 && el("p", {}, "The same files are in both folders of each row. Make the folder main in which you want to keep them. "
      + "This settles all rows with that folder at once."),
    data.shared_folders.length > 0 && table("Folders that share the most copies", [["Folder"], ["Folder"], ["Files", "number"], ["Size", "number"], ["Suggestion"]],
      data.shared_folders.map((row) => el("tr", {}, ...row.folders.map(folder), el("td", { class: "number" }, row.files.toLocaleString()),
        el("td", { class: "number" }, size(row.bytes)), el("td", { class: "path" }, result(row.folders))))),
    data.decided_copies > 0 && el("p", {}, `You have decided what to keep for ${count(data.decided_copies, "extra copy", "extra copies")} (${size(data.decided_bytes)}). `,
      el("a", { href: "/extra-copies.csv", download: "" }, "Save them as a list"), ". Iksha deletes nothing."),
  ];
}

async function duplicates() {
  const data = await api(`/api/duplicates?view=${encodeURIComponent(view)}`);
  const picker = el("select", { id: "view", onchange: (event) => { view = event.target.value; render(); } },
    [["open", "To review"], ["revisit", "Revisit later"], ["dismissed", "Dismissed"], ["all", "All"]].map(
      ([value, label]) => el("option", { value, selected: value === view }, label)));
  const waiting = data.unresolved;
  return [
    el("h2", {}, "Duplicates"),
    figures([["All identical copies", size(data.identical_bytes)], ["Number of copies", data.identical_copies.toLocaleString()],
      ["Potential excess", size(data.excess_bytes)], ["Groups", data.groups_total.toLocaleString()]]),
    el("p", {}, "Potential excess counts only copies that stand on their own. "
      + (data.not_counted.length ? "The table shows why the others are left out. Being left out does not mean that a copy is needed." : "")),
    data.not_counted.length > 0 && table("Copies that are not counted", [["Reason"], ["Copies", "number"], ["Size", "number"]],
      data.not_counted.map((row) => el("tr", {}, el("td", {}, `${row.text[0].toUpperCase()}${row.text.slice(1)}`),
        el("td", { class: "number" }, row.copies.toLocaleString()), el("td", { class: "number" }, size(row.bytes))))),
    data.away > 0 && el("p", { class: "actions" }, el("button", {
      onclick: () => act("/api/recheck", {}, "All copies were looked up again."),
    }, "Look for these copies again"), "Do this first if the drive was disconnected or asleep."),
    data.protections.length > 0 && table("Protected folders, including everything inside them", [["Folder"], [""]],
      data.protections.map((item) => el("tr", {}, el("td", { class: "path" }, item.path), el("td", {}, el("button", {
        "aria-label": `Stop protecting ${item.path}`,
        onclick: () => act("/api/unprotect", { id: item.id }, "The folder is no longer protected."),
      }, "Stop protecting"))))),
    el("p", { class: "note" }, data.note),
    ...sharedFolders(data),
    el("div", { class: "actions" }, el("label", { for: "view" }, "Show"), picker),
    waiting.count > 0 && el("p", {}, `${count(waiting.count, "file")} may match another file but could not be `
      + "confirmed. Press “Check duplicates” on the Overview page."),
    data.groups.length ? data.groups.map(groupCard) : el("p", {}, "No groups in this view."),
  ];
}

const SOUND = { none: "no sound was recorded", quiet: "very quiet", heard: "there is sound, so listen first", unknown: "the sound could not be checked" };
const LEVELS = {
  1: ["The whole video, without much sound", "Some may have been recorded by accident. These are quick to check."],
  2: ["The whole video, but with sound", "Someone may be talking, so listen before you decide."],
  3: ["Only a part of the video", "The rest looks normal, so the video itself is probably worth keeping."],
};
const JUDGE = [["keep", "Worth keeping"], ["discard", "Not needed"], ["unsure", "Not sure"]];
let judged = "open";

/* Ends are rounded down, because a clip must not end after its recording. */
const clock3 = (value) => Math.floor(value * 1000) / 1000;
const minutes = (value) => `${Math.floor(value / 60)}:${String(Math.floor(value % 60)).padStart(2, "0")}`;

function suggestion(item) {
  const name = fileName(item.path);
  return el("article", { "aria-label": name, class: "suggestion" },
    el("img", { src: `/media/preview?id=${item.content_id}`, alt: "", loading: "lazy", onerror: noPicture }),
    el("div", {},
      el("h4", { class: "path" }, el("a", { href: `#recording/${item.content_id}` }, name)),
      el("p", { class: "note path" }, `${minutes(item.duration)} long, ${size(item.size)}${item.copies > 1 ? `, ${item.copies} copies` : ""}. ${item.path}`),
      el("ul", {}, item.findings.map((found) => el("li", {},
        el("a", { href: `#recording/${item.content_id}/${clock3(found.start)}` }, `${minutes(found.start)} to ${minutes(found.end)}`),
        `: ${found.text}, ${SOUND[found.sound]} `,
        found.end - found.start > 0.1 && el("button", {
          class: "small", "aria-label": `Save ${minutes(found.start)} to ${minutes(found.end)} of ${name} as a clip`,
          onclick: () => act("/api/clip", {
            content_id: item.content_id, start: clock3(found.start), end: clock3(found.end), labels: [found.text.split(",")[0]],
          }, "Clip saved. You can change it on the page of the recording."),
        }, "Save as clip")))),
      el("div", { class: "actions" }, JUDGE.map(([value, label]) => el("button", {
        "aria-pressed": String(item.decision === value), "aria-label": `${label}: ${name}`,
        onclick: () => act("/api/judge", { content_id: item.content_id, decision: item.decision === value ? null : value }, "Saved"),
      }, label)))));
}

async function askLook(event, kind = "look") {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const { places } = await api(`/api/${kind}/places`);
    const slot = document.getElementById("card");
    if (slot && button.isConnected) button.closest(".actions").after(slot); // The Find page has two such buttons.
    showCard(lookCard(places, kind), places.length ? "look-folder" : "look-close");
  } catch (error) { status.textContent = error.message; }
  button.disabled = false;
}

const LOOK = {
  look: ["Look at videos", "Iksha measures brightness, sharpness, movement and sound.", "Files are only read. Nothing is sent anywhere, and no AI is used.", "Start looking"],
  see: ["Let Iksha see videos", "The selected model looks at one picture about every four seconds.", "Files are only read. The sound is not used.", "Start"],
  hear: ["Let Iksha hear videos", "The selected model writes down what people say.", "Files are only read. Words can be wrong, above all with wind or music.", "Start"],
};

function lookCard(places, kind) {
  const [title, what, note, start] = LOOK[kind];
  const close = el("button", { type: "button", id: "look-close", onclick: () => showCard(null) }, places.length ? "Cancel" : "Close");
  if (!places.length) return el("article", { "aria-label": title }, el("p", {}, kind === "hear" ? "There are no recordings left to listen to." : "There are no videos left to look at."), close);
  const picker = el("select", { id: "look-folder", required: true }, el("option", { value: "" }, "Choose a folder"),
    places.map((place) => el("option", { value: place.dir_id }, `${place.path} (${count(place.files, kind === "hear" ? "recording" : "video")}, ${size(place.bytes)})`)));
  return el("article", { "aria-label": title }, el("h3", {}, title),
    el("p", {}, what, " Start with one folder to see how long it takes. "
      + "You can stop at any time and continue later."),
    el("p", { class: "note" }, note),
    el("form", { class: "stack", onsubmit: (event) => { event.preventDefault(); startJob(kind, { dir_id: Number(picker.value) }); } },
      el("label", { for: picker.id }, "Folder, including the folders inside it"), picker,
      el("div", { class: "actions" }, el("button", { type: "submit" }, start), close)));
}

async function review() {
  const data = await api(`/api/suggestions?view=${encodeURIComponent(judged)}`);
  const { counts } = data;
  const picker = el("select", { id: "judged", onchange: (event) => { judged = event.target.value; render(); } },
    [["open", "To review"], ...JUDGE].map(([value, label]) => el("option", { value, selected: value === judged }, `${label} (${data.views[value].toLocaleString()})`)));
  const groups = judged === "open" ? Object.entries(LEVELS) : [["", ["", ""]]];
  return [
    el("h2", {}, "Review"),
    el("p", {}, "Videos that may be worth a look first. These are only hints: a dark or still video can still matter to you."),
    figures([["Looked at", counts.looked.toLocaleString()], ["Not looked at yet", counts.waiting.toLocaleString()],
      ["Could not be read", counts.failed.toLocaleString()]]),
    el("div", { class: "actions" }, el("button", { disabled: jobRunning || !counts.videos, onclick: askLook }, "Look at videos"),
      el("label", { for: "judged" }, "Show"), picker),
    el("div", { id: "card" }),
    ...groups.flatMap(([level, [title, text]]) => {
      const items = data.items.filter((item) => !level || String(item.level) === level);
      return items.length ? [title && el("h3", {}, title), text && el("p", { class: "note" }, text), ...items.map(suggestion)] : [];
    }),
    data.total > data.items.length && el("p", {}, `Showing the first ${data.items.length} of ${data.total.toLocaleString()}. Decide on some to see more.`),
    !data.items.length && el("p", {}, judged !== "open" ? "No videos in this view."
      : counts.looked ? "Nothing to check in the videos that Iksha has looked at." : "Press “Look at videos” to begin."),
    data.judged.length > 0 && table("How well the hints fit your decisions", [["Hint"], ...JUDGE.map(([, label]) => [label, "number"])],
      data.judged.map((row) => el("tr", {}, el("td", {}, row.text), JUDGE.map(([value]) => el("td", { class: "number" }, row[value]))))),
  ];
}

const KIND = { video: "Videos", photo: "Photos", audio: "Sound", "": "Everything" };
const plainQuery = (values) => new URLSearchParams(Object.entries(values).filter(([, value]) => value)).toString();
let pictures = 0; // Answers to an older search are dropped.
let speeches = 0;

let asking = false; // One question is enough for a page full of pictures.
/* A picture or player only knows that it failed. The server knows why, for example that the drive is out of reach. */
async function explain(src, otherwise) {
  if (asking) return;
  asking = true;
  const here = location.hash;
  try {
    const answer = await fetch(src, { headers: { Range: "bytes=0-0" } });
    const reason = answer.status === 404 ? (await answer.json()).error : otherwise;
    if (reason && location.hash === here) status.textContent = reason;
  } catch { status.textContent = "Iksha does not answer. Is it still running?"; } finally { asking = false; }
}
const noPicture = (event) => { event.target.hidden = true; explain(event.target.src); };

const when = (file) => [file.taken ? clockTime(file.taken).slice(0, 16) : "no date", file.camera, file.event].join(" · ");
const typed = (text) => text.split(",").join(" ").slice(0, 60);

function hit(file, range, note, labels) {
  const name = fileName(file.path);
  const at = range ? clock3(range.best ?? range.start) : null;
  const from = range ? `/${clock3(range.start)}` : "";
  return el("article", { class: "hit", "aria-label": range ? `${name} at ${minutes(range.start)}` : name },
    file.kind !== "audio" && el("a", { href: `#recording/${file.content_id}${from}`, tabindex: "-1", "aria-hidden": "true" }, el("img", {
      src: `/media/preview?id=${file.content_id}${at === null ? "" : `&at=${at}`}`, alt: "", loading: "lazy",
      onerror: noPicture,
    })),
    el("div", {},
      el("a", { class: "path", href: `#recording/${file.content_id}${from}`, title: file.path },
        range ? `${minutes(range.start)} to ${minutes(range.end)} in ${name}` : name),
      range && range.text && el("p", { class: "said", dir: "auto" }, `“${range.text}”`),
      el("p", { class: "note path" }, when(file)), note && el("p", { class: "note" }, note),
      labels && range.end > range.start && el("button", {
        class: "small", "aria-label": `Save ${minutes(range.start)} to ${minutes(range.end)} of ${name} as a clip`,
        onclick: async (event) => {
          const button = event.currentTarget;
          button.disabled = true;
          try {
            await api("/api/clip", { content_id: file.content_id, start: clock3(range.start), end: clock3(range.end), labels });
            button.textContent = "Saved";
            status.textContent = "Clip saved. You can change it on the page of the recording.";
          } catch (error) { button.disabled = false; status.textContent = error.message; }
        },
      }, "Save as clip")));
}

/* Comes after the other results, because the model may need some seconds to start. */
async function findPictures(values, box) {
  const mine = ++pictures;
  if (values.q) box.replaceChildren(el("h3", {}, "Seen in the picture"), el("p", { class: "note" }, "Searching…"));
  let data;
  try {
    data = await api(`/api/find/pictures?${plainQuery(values)}`);
  } catch (error) { data = { ready: true, moments: [], seen: 0, reason: error.message }; }
  if (mine !== pictures) return;
  const see = el("button", { id: "see", disabled: jobRunning, onclick: (event) => askLook(event, "see") }, "Let Iksha see videos");
  const leaves = data.destination && data.destination !== "this computer" && `Pictures and words are sent to ${data.destination}. `;
  box.replaceChildren(...[
    el("h3", {}, "Seen in the picture"),
    !data.ready ? el("p", { class: "note" }, `Not possible yet: ${data.reason}. The search by names, places and labels works without it.`)
      : el("div", { class: "actions" }, see, el("span", { class: "note" }, leaves, `${count(data.seen, "video")} seen so far.`)),
    data.ready && data.reason && el("p", {}, data.reason),
    data.moments.length > 0 && el("p", { class: "note" }, "Best first. The model always names something, even if nothing really fits. The times are estimates. Describe the whole scene: “cycling in the rain” works better than “rain”."),
    data.moments.length > 0 && el("div", { class: "hits" }, data.moments.map((found) => hit(found.file, found, null, [typed(values.q)]))),
    data.ready && values.q && data.seen > 0 && !data.moments.length && !data.reason && el("p", {}, "Nothing in this selection was seen yet."),
  ].filter(Boolean));
}

/* On its own, so that neither search has to wait for the other one. */
async function findSpeech(values, box) {
  const mine = ++speeches;
  if (values.q) box.replaceChildren(el("h3", {}, "Said in the video"), el("p", { class: "note" }, "Searching…"));
  let data;
  try {
    data = await api(`/api/find/speech?${plainQuery(values)}`);
  } catch (error) { data = { ready: true, moments: [], heard: 0, reason: error.message }; }
  if (mine !== speeches) return;
  const hear = el("button", { id: "hear", disabled: jobRunning, onclick: (event) => askLook(event, "hear") }, "Let Iksha hear videos");
  const leaves = data.destination && data.destination !== "this computer" && `Sound is sent to ${data.destination}. `;
  box.replaceChildren(...[
    el("h3", {}, "Said in the video"),
    !data.ready ? el("p", { class: "note" }, `Not possible yet: ${data.reason}. The search by names, places and labels works without it.`)
      : el("div", { class: "actions" }, hear, el("span", { class: "note" }, leaves, `${count(data.heard, "recording")} heard so far.`)),
    data.ready && data.reason && el("p", {}, data.reason),
    data.moments.length > 0 && el("p", { class: "note" }, data.partial && "Nobody says all of the words together. These moments have most of them. ",
      "Newest first. A model wrote this down, so words can be wrong."),
    data.moments.length > 0 && el("div", { class: "hits" }, data.moments.map((found) => hit(found.file, found, null, []))),
    data.ready && values.q && data.heard > 0 && !data.moments.length && !data.reason
      && el("p", {}, "Nobody says this in the recordings that Iksha has heard in this selection."),
  ].filter(Boolean));
}

async function find(...parts) {
  const [q = "", kind = "video", camera = "", year = "", folder = ""] = parts.map((part) => (part === undefined ? undefined : decodeURIComponent(part)));
  const values = { q, kind: kind === "all" ? "" : kind, camera, year, folder };
  const data = await api(`/api/find?${plainQuery(values)}`);
  const select = (id, label, items, value) => [el("label", { for: id }, label), el("select", { id },
    items.map(([key, text]) => el("option", { value: key, selected: key === value }, text)))];
  const input = (id, label, value, extra) => [el("label", { for: id }, label), el("input", { id, value, maxlength: "300", ...extra })];
  const form = el("form", { role: "search", onsubmit: (event) => {
    event.preventDefault();
    const field = (id) => document.getElementById(id).value.trim();
    const next = `#find/${[field("find-q"), field("find-kind") || "all", field("find-camera"), field("find-year"), field("find-folder")]
      .map(encodeURIComponent).join("/")}`;
    if (location.hash === next) render(); else location.hash = next;
  } },
  el("div", { class: "actions" }, input("find-q", "What are you looking for?", q, { type: "search", placeholder: "group ride from behind in rain" }),
    el("button", { type: "submit" }, "Find")),
  el("div", { class: "actions filters" },
    select("find-kind", "Show", Object.entries(KIND), values.kind),
    select("find-camera", "Camera", [["", "Any"], ...data.cameras.map((name) => [name, name])], camera),
    select("find-year", "Year", [["", "Any"], ...data.years.map((name) => [name, name])], year),
    input("find-folder", "Folder contains", folder, { type: "text" })));
  const box = el("section", { "aria-label": "Seen in the picture" });
  const said = el("section", { "aria-label": "Said in the video" });
  findPictures(values, box);
  findSpeech(values, said);
  const asked = q || camera || year || folder;
  const matches = data.partial && data.total + data.clips.length > 0;
  return [
    el("h2", {}, "Find"), form, el("div", { id: "card" }), box, said,
    asked && el("h3", {}, "Found by name, place, date or label"),
    asked && data.missing.length > 0 && el("p", {}, `Not found anywhere: ${data.missing.join(", ")}.`),
    asked && matches && el("p", {}, "No file has all of the words. These have most of them."),
    asked && data.clips.length > 0 && el("h4", {}, "Your clips"),
    asked && data.clips.length > 0 && el("div", { class: "hits" }, data.clips.map((clip) => hit(clip.file, clip, clip.labels.join(", ")))),
    asked && data.files.length > 0 && el("h4", {}, `Files (${data.total.toLocaleString()})`),
    asked && el("div", { class: "hits" }, data.files.map((file) => hit(file, null, file.copies > 1 && `${file.copies} copies`))),
    asked && data.total > data.files.length && el("p", {}, `Showing the newest ${data.files.length}. Add a word or a filter to narrow it down.`),
    asked && !data.total && !data.clips.length && el("p", {}, "No names, places or labels fit. Try fewer words, or show everything instead of videos only."),
    !asked && el("p", { class: "note" }, "You can use names of folders, events, cameras, months and your own clip labels. The more words fit, the better."),
  ];
}

const seconds = (value) => `${Math.floor(value / 60)}:${(value % 60).toFixed(2).padStart(5, "0")}`;
const fileName = (path) => path.split(/[\\/]/).pop();

function describe(item) {
  if (!item.metadata) return item.problem ? `Could not be read: ${item.problem}` : (item.kind === "photo" || item.kind === "raw" ? "" : "Not read yet. Press “Read dates” on the Overview page.");
  const { video, audio, duration } = item.metadata;
  return [duration && seconds(duration), video && `${video.width}×${video.height}`, video && video.codec, video && video.hdr,
    audio && `${audio.codec} sound`].filter(Boolean).join(", ");
}

async function recordings(after) {
  const data = await api(`/api/recordings?after=${encodeURIComponent(after || 0)}`);
  return [
    el("h2", {}, "Recordings"),
    data.items.length ? table("Identified media", [["Name"], ["Details"], ["Size", "number"], ["Copies", "number"], ["Clips", "number"]],
      data.items.map((item) => el("tr", {},
        el("td", { class: "path" }, el("a", { href: `#recording/${item.content_id}` }, fileName(item.paths[0]))),
        el("td", {}, describe(item)), el("td", { class: "number" }, size(item.size)),
        el("td", { class: "number" }, item.paths.length), el("td", { class: "number" }, item.clips))))
      : el("p", {}, "Nothing here yet. Press “Read dates” on the Overview page."),
    data.next && el("a", { href: `#recordings/${data.next}` }, "Next page"),
  ];
}

function clipForm(item, player, clip) {
  const field = (name, label, value, extra = {}) => {
    const input = el("input", { id: `${name}-${clip ? clip.clip_id : "new"}`, name, value, ...extra });
    return [el("label", { for: input.id }, label), input];
  };
  const number = { type: "number", step: "0.001", min: "0", max: item.metadata.duration, required: true };
  const mark = (name, label) => player && el("button", {
    type: "button", onclick: () => { form.elements[name].value = player.currentTime.toFixed(3); },
  }, label);
  const form = el("form", {
    class: "clip", "aria-label": clip ? `Clip at ${seconds(clip.start)}` : "New clip",
    onsubmit: (event) => {
      event.preventDefault();
      const values = form.elements;
      act("/api/clip", {
        clip_id: clip ? clip.clip_id : null, content_id: item.content_id, start: Number(values.start.value),
        end: Number(values.end.value), labels: values.labels.value.split(","), note: clip ? clip.note : "",
      }, "Clip saved");
    },
  },
  field("start", "Start (s)", clip ? clip.start : 0, number), mark("start", "Set start here"),
  field("end", "End (s)", clip ? clip.end : "", number), mark("end", "Set end here"),
  field("labels", "Labels, separated by commas", clip ? clip.labels.join(", ") : ""),
  el("button", { type: "submit" }, clip ? "Save" : "Add clip"),
  clip && player && el("button", { type: "button", onclick: () => playRange(player, clip) }, "Play clip"),
  clip && el("button", { type: "button", onclick: () => act("/api/clip/remove", { clip_id: clip.clip_id }, "Clip removed") }, "Remove clip"));
  return form;
}

function playRange(player, clip) {
  const stop = () => {
    if (player.paused) return;
    if (player.currentTime >= clip.end) player.pause();
    else requestAnimationFrame(stop); // Checked for every frame, because timeupdate is too coarse.
  };
  player.currentTime = clip.start;
  player.play().then(stop, (error) => { status.textContent = `Playback failed: ${error.message}`; });
}

async function recording(id, at) {
  const item = await api(`/api/recording?id=${encodeURIComponent(id)}`);
  const src = `/media/play?id=${item.location_id}`;
  const failed = () => explain(src, "Your browser cannot play this format. Clips can still be edited.");
  const timed = item.metadata && item.metadata.duration;
  const preview = `/media/preview?id=${item.content_id}`;
  const player = !timed ? null : item.metadata.video
    ? el("video", { src, controls: true, preload: "metadata", poster: preview, onerror: failed })
    : el("audio", { src, controls: true, preload: "metadata", onerror: failed });
  if (player && page.time && page.id === id && page.at === at) player.currentTime = page.time;
  else if (player && Number(at) > 0) player.currentTime = Number(at);
  page = { id, at, player };
  return [
    el("h2", { class: "path" }, fileName(item.paths[0])),
    el("p", {}, describe(item)),
    player || ((item.metadata || item.kind === "raw" || item.kind === "photo") && el("img", {
      src: preview, alt: "", onerror: noPicture,
    })),
    item.metadata && item.metadata.captured_at && el("p", { class: "note" },
      `Captured ${item.metadata.captured_at} (${item.metadata.captured_at_source})`),
    el("h3", {}, "Locations"), el("ul", {}, item.paths.map((path) => el("li", { class: "path" }, path))),
    timed && el("h3", {}, "Clips"),
    timed && item.items.map((clip) => clipForm(item, player, clip)),
    timed && clipForm(item, player, null),
  ];
}

const SOURCE = {
  missing: "The recording is missing", unidentified: "The file changed. Press “Read dates” on the Overview page",
  replaced: "The file was replaced. Check it before you link this clip to the new version",
};

async function clipList(label) {
  const data = await api(`/api/clips${label ? `?label=${encodeURIComponent(decodeURIComponent(label))}` : ""}`);
  return [
    el("h2", {}, label ? `Clips labelled ${decodeURIComponent(label)}` : "Clips"),
    el("p", { class: "actions" }, el("a", { href: "#clips" }, "All"), data.labels.map((entry) => el("a", {
      href: `#clips/${encodeURIComponent(entry.label)}`,
    }, `${entry.label} (${entry.clips})`))),
    data.items.length ? table("Saved clips", [["Recording"], ["Range"], ["Labels"], ["Source"]], data.items.map((clip) => el("tr", {},
      el("td", { class: "path" }, clip.source.state === "ready"
        ? el("a", { href: `#recording/${clip.content_id}` }, fileName(clip.source.path)) : fileName(clip.source.path)),
      el("td", { class: "number" }, `${seconds(clip.start)} – ${seconds(clip.end)}`),
      el("td", {}, clip.labels.join(", ")),
      el("td", {}, SOURCE[clip.source.state] || "Ready", clip.source.state === "replaced" && el("button", {
        onclick: () => act("/api/clip/relink", { clip_id: clip.clip_id }, "Clip linked to the new version"),
      }, "Link to new version")))))
      : el("p", {}, "No clips here. Open a recording to add one."),
  ];
}

async function library() {
  const data = await api("/api/library");
  const plan = data.if_moved;
  const years = [...new Set(data.events.map((event) => event.year))]
    .sort((a, b) => (a === "Unclassified") - (b === "Unclassified") || b.localeCompare(a));
  return [
    el("h2", {}, "Library"),
    el("p", { class: "note" }, "A view by year, event and camera. Your files stay where they are."),
    data.not_analysed > 0 && el("p", {}, `${count(data.not_analysed, "media file")} not analysed yet and not shown. Press “Read dates” on the Overview page.`),
    years.map((year) => table(year, [["Event"], ["Cameras"], ["Files", "number"], ["Size", "number"]],
      data.events.filter((event) => event.year === year).map((event) => el("tr", {},
        el("td", { class: "path" }, el("a", { href: eventLink(event.year, event.event) }, event.event)),
        el("td", {}, Object.entries(event.cameras).map(([name, n]) => `${name} (${n})`).join(", ")),
        el("td", { class: "number" }, event.files.toLocaleString()), el("td", { class: "number" }, size(event.bytes)))))),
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
}

function difference(seconds) {
  let rest = Math.abs(seconds);
  const parts = [[86400, "day"], [3600, "hour"], [60, "minute"], [1, "second"]].map(([length, unit]) => {
    const number = Math.floor(rest / length);
    rest %= length;
    return number ? count(number, unit) : "";
  }).filter(Boolean);
  return parts.length ? `${parts.join(" ")} ${seconds > 0 ? "later" : "earlier"}` : "no change";
}

const clockTime = (stamp) => stamp.replace("T", " ");
const eventLink = (year, event) => `#event/${encodeURIComponent(year)}/${encodeURIComponent(event)}`;

async function clock(year, name, camera) {
  const where = { year: decodeURIComponent(year), event: decodeURIComponent(name) };
  camera = decodeURIComponent(camera);
  const data = await api(`/api/library/event?${new URLSearchParams({ ...where, camera })}`);
  const items = data.items.filter((item) => item.written);
  const known = camera !== "Unknown camera";
  const file = el("select", { id: "clock-file" }, items.map((item) => el("option", { value: item.content_id },
    `${item.name}, ${clockTime(item.written)}`)));
  const actual = el("input", { id: "clock-actual", type: "datetime-local", step: "1", required: true });
  const picture = el("img", { alt: "Preview of the chosen file" });
  const result = el("p", { id: "clock-result", role: "status" });
  const scope = (value, text, checked) => el("label", {},
    el("input", { type: "radio", name: "scope", value, checked }), " ", text);
  const reach = el("span", {});
  const chosen = () => items.find((item) => String(item.content_id) === file.value);
  /* Both times are plain clock times. Reading them as UTC avoids daylight saving gaps on this computer. */
  const shift = () => (Date.parse(`${actual.value}Z`) - Date.parse(`${chosen().written}Z`)) / 1000;
  const explain = () => {
    result.textContent = actual.value ? `The camera's times will be shown ${difference(shift())}.`.replace("shown no change", "shown as written") : "";
  };
  const choose = () => {
    picture.hidden = chosen().kind === "audio";
    picture.src = `/media/preview?id=${chosen().content_id}`;
    actual.value = chosen().taken;
    /* The server applies the same rule. Beyond the listed files the number is not known here. */
    const same = items.filter((item) => item.correction === chosen().correction).length;
    reach.textContent = "This camera in this event" + (data.files > data.items.length ? "" : ` (${count(same, "file")})`)
      + (same < items.length ? ", without files that have another correction" : "");
    explain();
  };
  picture.addEventListener("error", () => { picture.hidden = true; });
  file.addEventListener("change", choose);
  actual.addEventListener("input", explain);
  if (items.length) choose();
  return [
    el("p", {}, el("a", { href: eventLink(where.year, where.event) }, `Back to ${where.event}`)),
    el("h2", { class: "path" }, `Fix the clock of ${camera}`),
    el("p", { class: "note" }, "Choose a file whose real time you know. Your files are not changed, only where Iksha shows them."),
    !items.length ? el("p", {}, "No file from this camera has a time of its own.") : el("form", {
      class: "stack", onsubmit: async (event) => {
        event.preventDefault();
        try {
          const saved = await api("/api/clock", {
            ...where, content_id: chosen().content_id, actual: actual.value,
            whole_camera: event.target.elements.scope.value === "camera",
          });
          location.hash = eventLink(saved.year, saved.event);
        } catch (error) { status.textContent = error.message; }
      },
    },
    el("label", { for: "clock-file" }, "File, with the time the camera wrote"), file, picture,
    el("label", { for: "clock-actual" }, "Real date and time"), actual, result,
    el("fieldset", {}, el("legend", {}, "Correct"),
      scope("event", reach, true),
      known && scope("camera", "Every file from this camera model", false)),
    el("div", { class: "actions" }, el("button", { type: "submit" }, "Save correction"))),
  ];
}

async function eventPage(year, name) {
  const where = { year: decodeURIComponent(year), event: decodeURIComponent(name) };
  const data = await api(`/api/library/event?${new URLSearchParams(where)}`);
  const cameras = [...new Set(data.items.map((item) => item.camera))];
  return [
    el("p", {}, el("a", { href: "#library" }, "Library")),
    el("h2", { class: "path" }, `${data.year}: ${data.event}`),
    el("form", {
      class: "clip", onsubmit: async (event) => {
        event.preventDefault();
        const wanted = event.target.elements.name.value;
        try {
          await api("/api/library/name", { ...where, name: wanted });
          location.hash = "#library";
        } catch (error) { status.textContent = error.message; }
      },
    }, el("label", { for: "event-name" }, "Event name"), el("input", { id: "event-name", name: "name", value: data.event }),
    el("button", { type: "submit" }, "Save name")),
    data.files > data.items.length && el("p", {}, `Showing the first ${data.items.length} of ${data.files} files.`),
    cameras.flatMap((camera) => [data.items.some((item) => item.camera === camera && item.written) && el("p", { class: "clock-link" },
      el("a", { href: `#clock/${year}/${name}/${encodeURIComponent(camera)}` }, `Fix clock of ${camera}`)),
    table(camera, [["Name"], ["Taken"], ["Date from"], ["Copies", "number"]],
      data.items.filter((item) => item.camera === camera).map((item) => el("tr", {},
        el("td", { class: "path" }, el("a", { href: `#recording/${item.content_id}` }, item.name)),
        el("td", {}, item.taken ? `${item.taken.replace("T", " ")} ${item.time_zone || "(time zone unknown)"}` : "Unknown"),
        el("td", {}, item.date_source || "", item.correction !== 0 && el("div", { class: "muted" },
          `corrected, camera wrote ${clockTime(item.written)}`)),
        el("td", { class: "number" }, item.copies))))]),
  ];
}

let page = {};
const SECTION = {
  find: "find", review: "review", library: "library", event: "library", clock: "library", duplicates: "duplicates", recordings: "recordings", recording: "recordings", clips: "clips",
};
const PAGES = { find, review, library, event: eventPage, clock, duplicates, folder, recordings, recording, clips: clipList };

async function act(path, body, message) {
  try {
    await api(path, body);
    await render();
    status.textContent = message;
  } catch (error) {
    status.textContent = error.message;
  }
}

const focusKey = (node) => node.id || node.getAttribute("aria-label") || node.textContent;

async function render() {
  clearTimeout(timer);
  const mine = ++request;
  const [name, id, ...extra] = location.hash.slice(1).split("/");
  page.time = page.player && page.player.currentTime;
  for (const link of document.querySelectorAll("nav a")) {
    const current = link.hash === `#${SECTION[name] || "overview"}`;
    current ? link.setAttribute("aria-current", "page") : link.removeAttribute("aria-current");
  }
  const slow = setTimeout(() => { if (mine === request) status.textContent = "Loading…"; }, 400);
  try {
    const content = await (PAGES[name] || overview)(id, ...extra);
    if (mine !== request) return;
    status.textContent = "";
    const active = document.activeElement;
    const key = main !== active && main.contains(active) ? focusKey(active) : null;
    main.replaceChildren(...content.flat().filter(Boolean));
    if (key) ([...main.querySelectorAll("a, button, select")].find((node) => focusKey(node) === key) || main).focus();
  } catch (error) {
    if (mine === request) {
      status.textContent = error.message;
      main.replaceChildren(el("p", {}, "This page could not be loaded."), el("button", { onclick: () => render() }, "Try again"));
    }
  } finally {
    clearTimeout(slow);
  }
}

showJob();
addEventListener("hashchange", async () => { await render(); main.focus(); });
render();
