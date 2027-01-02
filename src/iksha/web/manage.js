"use strict";

/* Folders, current work, identical files and camera clocks. */

let view = "open";
let timer = 0;
let jobTimer = 0;
let jobRunning = false;
let scanning = false;
let plan = null;
let adding = false;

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

const JOBS = { dates: "Reading dates", duplicates: "Checking duplicates", look: "Looking at videos", see: "Learning what videos show", export: "Saving clips as video files" };

function outcome(job) {
  if (job.state === "failed") return `${JOBS[job.kind]} failed: ${job.error}`;
  if (job.state === "stopped") return `${JOBS[job.kind]} was stopped. Finished work is kept. Start it again to continue.`;
  const { new: fresh, problems, notes } = job.result;
  if (job.kind === "export") return [`${count(fresh, "clip")} saved as video files in ${job.result.folder}.`, ...notes].join(" ");
  return [`${JOBS[job.kind]} is finished: ${fresh ? `${count(fresh, "new result")}` : "nothing new to read"}.`,
    problems && `${count(problems, "file")} could not be read or compared. If files changed since the last scan, scan again. If the drive was disconnected, connect it and start again. Otherwise some may be damaged.`,
    ...notes].filter(Boolean).join(" ");
}

/* The button in the top bar always tells what Iksha is doing. The details open below it. */
async function showJob() {
  clearTimeout(jobTimer);
  let answer;
  try {
    answer = await api("/api/job");
  } catch (error) {
    if (jobRunning) say(error.message);
    jobTimer = setTimeout(showJob, 5000);
    return;
  }
  const { job } = answer;
  const running = Boolean(job && job.state === "running");
  const ended = jobRunning && !running || scanning && !answer.scanning;
  const started = running && !jobRunning;
  jobRunning = running;
  scanning = answer.scanning;
  for (const button of document.querySelectorAll("#see")) button.disabled = running; // The Find page is not drawn again.
  const box = document.getElementById("job");
  const pill = document.getElementById("busy");
  pill.hidden = !running && !scanning;
  if (!pill.hidden) {
    if (!pill.firstChild) pill.append(el("span", { class: "ring" }), el("span", { class: "label" }));
    const share = running && job.files ? job.share : null;
    pill.firstChild.classList.toggle("unknown", share === null);
    pill.firstChild.style.setProperty("--share", share ?? 0.25);
    pill.lastChild.textContent = running ? (share === null ? "Working" : `${Math.floor(share * 100)} %`) : "Scanning";
    pill.setAttribute("aria-label", `Current work: ${running ? JOBS[job.kind] : "scanning folders"}`);
  } else pill.replaceChildren();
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
  } else if (scanning) {
    box.replaceChildren(el("strong", {}, "Scanning folders"), el("span", {}, "You can search while this runs."), el("a", { class: "button", href: "#overview" }, "Show"));
  } else if (ended && job) {
    box.replaceChildren(...[el("span", { role: "status" }, outcome(job)),
      job.kind === "export" && job.result?.new > 0 && el("button", { onclick: () => act("/api/export/show", {}, "") }, "Show folder"), el("button", { onclick: () => openWork(false) }, "Close")].filter(Boolean));
    openWork(true); // The result stays until it is closed.
  } else if (!job || !box.textContent) openWork(false);
  jobTimer = setTimeout(showJob, running ? 1000 : 3000);
  if (ended) edits += 1;
  if (started && ["overview", "clips", "review"].includes(pageName())) render(); // The buttons are off while it runs.
  if (ended && ["overview", "clips", "library", "duplicates", "review"].includes(pageName())) render();
}

function openWork(open) {
  document.getElementById("job").hidden = !open;
  document.getElementById("busy").setAttribute("aria-expanded", String(open));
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
  say("Working out how much there is to read…");
  try {
    plan = await api("/api/plan");
    say("");
    showCard(planCard(), "start-check");
  } catch (error) {
    say(error.message);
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

function folderField(id, value = "") {
  const input = el("input", { id, value, autocomplete: "off", spellcheck: "false", required: true });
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
  return [input, browse];
}

async function askExport(list) {
  const { folder } = await api("/api/export");
  const [input, browse] = folderField("export-folder", folder);
  showCard(el("article", { "aria-label": "Save as video files" }, el("h3", {}, `Save ${count(list.length, "clip")} as video files`),
    el("p", {}, "Each clip becomes a new MP4 file, ready to post. Your recordings are only read, and no file is replaced. The place and the camera are left out of the new files."),
    el("form", { class: "actions", onsubmit: async (event) => {
      event.preventDefault();
      try {
        await api("/api/export", { clip_ids: list, folder: input.value });
        showCard(null);
        say("Saving the clips. You can go on using Iksha.");
        showJob();
      } catch (error) { say(error.message); }
    } },
    el("label", { for: input.id }, "Folder"), input, browse, el("button", { type: "submit", class: "main" }, "Save files"),
    el("button", { type: "button", onclick: () => showCard(null) }, "Cancel"))), input.id);
}

function addCard() {
  const [input, browse] = folderField("folder-path");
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
  if (running) timer = setTimeout(() => { if (pageName() === "overview") render(); }, 1500);
  const issues = scan ? scan.issues.filter((issue) => issue.severity === "error") : [];
  if (running) showJob();
  return [
    el("h2", { class: "title" }, "Sources"),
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
    el("div", { class: "pair" },
      el("article", { "aria-label": "More lists" }, el("h3", {}, "More lists"), el("div", { class: "actions" },
        el("a", { class: "button", href: "#duplicates" }, "Duplicates"), el("a", { class: "button", href: "#recordings" }, "All files"))),
      el("article", { "aria-label": "Look" }, el("h3", {}, "Look"), el("div", { class: "actions" }, Object.entries(THEMES).map(([name, text]) =>
        el("button", { "aria-pressed": String(theme() === name), onclick: () => { setTheme(name); render(); } }, icon(name), text))))),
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
    el("p", {}, el("a", { href: "#overview" }, "Sources")),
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
    el("h2", { class: "title" }, "Duplicates"),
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
      + "confirmed. Press “Check duplicates” on the Sources page."),
    data.groups.length ? data.groups.map(groupCard) : el("p", {}, "No groups in this view."),
  ];
}

async function askLook(event, kind = "look") {
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const { places } = await api(`/api/${kind}/places`);
    const slot = document.getElementById("card");
    if (slot && button.isConnected) button.closest(".actions").after(slot); // The Find page has two such buttons.
    showCard(lookCard(places, kind), places.length ? "look-folder" : "look-close");
  } catch (error) { say(error.message); }
  button.disabled = false;
}

const LOOK = {
  look: ["Look at videos", "Iksha measures brightness, sharpness, movement and sound.", "Files are only read. Nothing is sent anywhere, and no AI is used.", "Start looking"],
  see: ["Let Iksha see videos", "The selected model looks at one picture about every four seconds.", "Files are only read. The sound is not used.", "Start"],
};

function lookCard(places, kind) {
  const [title, what, note, start] = LOOK[kind];
  const close = el("button", { type: "button", id: "look-close", onclick: () => showCard(null) }, places.length ? "Cancel" : "Close");
  if (!places.length) return el("article", { "aria-label": title }, el("p", {}, "There are no videos left to look at."), close);
  const picker = el("select", { id: "look-folder", required: true }, el("option", { value: "" }, "Choose a folder"),
    places.map((place) => el("option", { value: place.dir_id }, `${place.path} (${count(place.files, "video")}, ${size(place.bytes)})`)));
  return el("article", { "aria-label": title }, el("h3", {}, title),
    el("p", {}, what, " Start with one folder to see how long it takes. "
      + "You can stop at any time and continue later."),
    el("p", { class: "note" }, note),
    el("form", { class: "stack", onsubmit: (event) => { event.preventDefault(); startJob(kind, { dir_id: Number(picker.value) }); } },
      el("label", { for: picker.id }, "Folder, including the folders inside it"), picker,
      el("div", { class: "actions" }, el("button", { type: "submit" }, start), close)));
}

function describe(item) {
  if (!item.metadata) return item.problem ? `Could not be read: ${item.problem}` : (item.kind === "photo" || item.kind === "raw" ? "" : "Not read yet. Press “Read dates” on the Sources page.");
  const { video, audio, duration } = item.metadata;
  return [duration && seconds(duration), video && `${video.width}×${video.height}`, video && video.codec, video && video.hdr,
    audio && `${audio.codec} sound`].filter(Boolean).join(", ");
}

async function recordings(after) {
  const data = await api(`/api/recordings?after=${encodeURIComponent(after || 0)}`);
  return [
    el("h2", { class: "title" }, "All files"),
    data.items.length ? table("Identified media", [["Name"], ["Details"], ["Size", "number"], ["Copies", "number"], ["Clips", "number"]],
      data.items.map((item) => el("tr", {},
        el("td", { class: "path" }, el("a", { href: `#recording/${item.content_id}` }, fileName(item.paths[0]))),
        el("td", {}, describe(item)), el("td", { class: "number" }, size(item.size)),
        el("td", { class: "number" }, item.paths.length), el("td", { class: "number" }, item.clips))))
      : el("p", {}, "Nothing here yet. Press “Read dates” on the Sources page."),
    data.next && el("a", { href: `#recordings/${data.next}` }, "Next page"),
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
        } catch (error) { say(error.message); }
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
