"use strict";

const main = document.getElementById("main");
const status = document.getElementById("status");
let view = "open";
let timer = 0;
let request = 0;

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
    const analysis = Object.values(item.analysis).reduce((sum, stage) => sum + stage.outstanding, 0);
    return el("tr", {},
      el("td", { class: "path" }, el("a", { href: `#folder/${item.dir_id}` }, item.path)),
      el("td", {}, el("span", { class: `state ${item.state}` }, item.state)),
      el("td", { class: "number" }, item.files.toLocaleString()),
      el("td", { class: "number" }, size(item.logical_bytes)),
      el("td", { class: "number" }, `${item.folders_complete} of ${item.folders}`),
      el("td", { class: "number" }, analysis.toLocaleString()),
      el("td", {}, time(item.complete_as_of)));
  });
}

const FOLDER_HEADS = [["Folder"], ["State"], ["Files", "number"], ["Size", "number"], ["Folders listed", "number"],
  ["Waiting for analysis", "number"], ["Complete as of"]];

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
          disabled: !data.roots.length,
          onclick: () => act("/api/scan", { dir_ids: data.roots.map((root) => root.dir_id) }, "Scan started"),
        }, "Scan all folders again"),
      running && el("span", {}, `${count(running.folders_done, "folder")} done, ${running.folders_waiting} waiting`)),
    data.roots.length
      ? table("Selected folders", FOLDER_HEADS, folderRows(data.roots))
      : el("p", {}, "No folders yet. Add one with: iksha scan FOLDER"),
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
        onclick: () => act("/api/protect", { location_id: member.location_id, protect: !isProtected }, "Saved"),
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

async function duplicates() {
  const data = await api(`/api/duplicates?view=${encodeURIComponent(view)}`);
  const picker = el("select", { id: "view", onchange: (event) => { view = event.target.value; render(); } },
    [["open", "To review"], ["revisit", "Revisit later"], ["dismissed", "Dismissed"], ["all", "All"]].map(
      ([value, label]) => el("option", { value, selected: value === view }, label)));
  const waiting = data.unresolved;
  return [
    el("h2", {}, "Duplicates"),
    figures([["Potential excess", size(data.excess_bytes)], ["Extra copies", data.excess_copies.toLocaleString()],
      ["Groups", data.groups_total.toLocaleString()]]),
    el("p", { class: "note" }, data.note),
    el("div", { class: "actions" }, el("label", { for: "view" }, "Show"), picker),
    waiting.count > 0 && el("p", {}, `${count(waiting.count, "file")} may match another file but could not be `
      + "confirmed. Run: iksha verify"),
    data.groups.length ? data.groups.map(groupCard) : el("p", {}, "No groups in this view."),
  ];
}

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
  const [page, id] = location.hash.slice(1).split("/");
  for (const link of document.querySelectorAll("nav a")) {
    const current = link.hash === `#${page === "duplicates" ? "duplicates" : "overview"}`;
    current ? link.setAttribute("aria-current", "page") : link.removeAttribute("aria-current");
  }
  try {
    const content = await (page === "duplicates" ? duplicates() : page === "folder" ? folder(id) : overview());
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
  }
}

addEventListener("hashchange", async () => { await render(); main.focus(); });
render();
