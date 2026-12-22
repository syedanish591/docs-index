"use strict";
// Every piece of server text (folder names, paths, errors, file names) goes in with textContent
// or value, never as HTML.

const $ = (id) => document.getElementById(id);
const state = { folders: [], selected: null, limits: { folders: 10, files: 20000 }, check: null };
const lastLabel = new Map();

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (value === true) node.setAttribute(key, "");
    else if (key === "text") node.textContent = value;
    else if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

function showBanner(text) {
  $("banner").textContent = text;
  $("banner").hidden = false;
}
function hideBanner() { $("banner").hidden = true; }
function announce(text) { $("status").textContent = text; }

async function api(method, path, body) {
  const options = { method, credentials: "same-origin", headers: {} };
  if (method !== "GET") {
    options.headers["Content-Type"] = "application/json";
    if (body !== undefined) options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (response.status === 401) {
    showBanner((data && data.message) || "This session is not valid. Run docs-index ui again.");
    throw new Error("session");
  }
  if (!response.ok) {
    const error = new Error((data && data.message) || "The request failed (" + response.status + ").");
    error.status = response.status;
    throw error;
  }
  return data;
}

const fmtDate = (iso) => (iso ? new Date(iso).toLocaleString() : "not yet");
function fmtBytes(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
  return (n / 1073741824).toFixed(2) + " GB";
}
const selectedFolder = () => state.folders.find((f) => f.id === state.selected) || null;

// ---- rendering ---------------------------------------------------------------------------

function render() {
  if (!selectedFolder()) state.selected = state.folders.length ? state.folders[0].id : null;
  const list = $("folders");
  list.replaceChildren(
    ...state.folders.map((folder) => {
      const button = el("button", { type: "button", "aria-current": String(folder.id === state.selected),
        onclick: () => { state.selected = folder.id; render(); } },
        el("strong", { text: folder.name }),
        el("span", { class: "meta" }, el("span", { class: "dot", "data-status": folder.status, "aria-hidden": "true" }),
          document.createTextNode(folder.label + " · " + folder.documents + " documents")));
      return el("li", {}, button);
    }),
  );
  $("empty").hidden = state.folders.length > 0;
  $("connect").disabled = state.folders.length >= state.limits.folders;
  renderFolder();
}

function row(list, name, value) {
  list.append(el("dt", { text: name }), el("dd", { text: value }));
}

function renderFolder() {
  const folder = selectedFolder();
  $("folder-view").hidden = !folder;
  if (!folder) return;
  $("folder-title").textContent = folder.name;
  $("folder-path").textContent = folder.path;
  $("folder-dot").dataset.status = folder.status;
  $("folder-label").textContent = folder.label;
  const notes = {
    downloading_model: "First run: the embedding model (about 66 MB) is being downloaded once.",
    starting: "Loading the embedding model.",
    waiting: "Another folder is indexing; this one is next.",
    unavailable: "The folder cannot be found (renamed, or a drive is unplugged). The index is kept.",
    paused: "Sync is paused. The index stays searchable.",
  };
  $("folder-note").textContent = notes[folder.status] || "";
  $("folder-warning").hidden = !folder.warning;
  $("folder-warning").textContent = folder.warning || "";
  $("folder-error").hidden = !folder.error;
  $("folder-error").textContent = folder.error || "";
  const progress = folder.progress;
  $("progress-box").hidden = !progress;
  if (progress) {
    $("folder-progress").value = progress.percent;
    $("progress-text").textContent = progress.done + " of " + progress.total + " files (" + progress.percent + "%)";
  }
  const stats = $("stats");
  stats.replaceChildren();
  const total = progress ? progress.total : folder.documents + folder.failed;
  row(stats, "Files indexed", folder.documents + " of " + total);
  row(stats, "Chunks", String(folder.chunks));
  row(stats, "Failed files", String(folder.failed));
  const watcher = { native: "watching for changes", poll: "checking every few minutes", off: "not watching" };
  row(stats, "Watcher", watcher[folder.watcher] || folder.watcher);
  row(stats, "Last sync", fmtDate(folder.last_sync));
  row(stats, "Queue", String(folder.queue_length));
  row(stats, "Cloud notice confirmed", fmtDate(folder.cloud_ack_at));
  $("pause").textContent = folder.paused ? "Resume sync" : "Pause sync";
  $("failed-count").textContent = String(folder.failed);
  $("failed-box").hidden = folder.failed === 0;
  if (folder.failed === 0) $("failed-box").open = false;
  if (folder.rebuilding) $("folder-note").textContent = "Re-indexing: answers are unavailable until it finishes.";
}

function note(folder) {
  const before = lastLabel.get(folder.id);
  if (before !== undefined && before !== folder.label.replace(/ \d+%$/, "")) {
    announce(folder.name + ": " + folder.label);
  }
  lastLabel.set(folder.id, folder.label.replace(/ \d+%$/, ""));
}

async function loadFolders() {
  const data = await api("GET", "/api/folders");
  state.limits = data.limits;
  state.folders = data.folders;
  state.folders.forEach((f) => lastLabel.set(f.id, f.label.replace(/ \d+%$/, "")));
  render();
}

let reloadTimer = null;
function reloadSoon() {
  if (reloadTimer) return;
  reloadTimer = setTimeout(() => { reloadTimer = null; loadFolders().catch(() => {}); }, 250);
}

// ---- live updates -----------------------------------------------------------------------

function listen() {
  const source = new EventSource("/api/events");
  source.addEventListener("hello", () => { hideBanner(); loadFolders().catch(() => {}); });
  source.addEventListener("folder.status", (event) => {
    const data = JSON.parse(event.data);
    const index = state.folders.findIndex((f) => f.id === data.id);
    if (index < 0) return reloadSoon();
    state.folders[index] = data;
    note(data);
    render();
  });
  source.addEventListener("folder.progress", (event) => {
    const data = JSON.parse(event.data);
    const folder = state.folders.find((f) => f.id === data.id);
    if (!folder) return;
    folder.progress = { done: data.done, total: data.total, percent: data.percent };
    folder.label = "Indexing " + data.percent + "%";
    render();
  });
  for (const kind of ["folders.changed", "sync.change", "resync"]) source.addEventListener(kind, reloadSoon);
  source.onerror = () => showBanner("docs-index ui has stopped or the connection dropped. If it stays like this, run docs-index ui in Terminal again. This page keeps trying.");
}

// ---- dialogs -----------------------------------------------------------------------------

function confirmDialog(title, text, yes) {
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
  $("confirm-yes").textContent = yes;
  const dialog = $("confirm-dialog");
  return new Promise((resolve) => {
    const finish = (value) => { dialog.close(); resolve(value); };
    $("confirm-yes").onclick = () => finish(true);
    $("confirm-no").onclick = () => finish(false);
    dialog.oncancel = () => resolve(false);
    dialog.showModal();
  });
}

async function act(promise, done) {
  try {
    await promise;
    if (done) announce(done);
    await loadFolders();
  } catch (error) {
    if (error.message !== "session") { $("folder-error").hidden = false; $("folder-error").textContent = error.message; }
  }
}

$("pause").addEventListener("click", () => {
  const folder = selectedFolder();
  if (folder) act(api("PATCH", "/api/folders/" + folder.id, { paused: !folder.paused }));
});
$("reindex").addEventListener("click", async () => {
  const folder = selectedFolder();
  if (!folder) return;
  const yes = await confirmDialog("Re-index “" + folder.name + "”?",
    "docs-index deletes this folder's index and builds it again. Answers for this folder are unavailable until it finishes. Your files are not changed.", "Re-index");
  if (yes) act(api("POST", "/api/folders/" + folder.id + "/reindex"), "Re-indexing " + folder.name);
});
$("remove").addEventListener("click", async () => {
  const folder = selectedFolder();
  if (!folder) return;
  const yes = await confirmDialog("Remove “" + folder.name + "”?",
    "docs-index deletes its index and chat history for this folder. Your files are not touched.", "Remove");
  if (yes) { state.selected = null; act(api("DELETE", "/api/folders/" + folder.id), "Removed " + folder.name); }
});
$("rename").addEventListener("click", () => {
  const folder = selectedFolder();
  if (!folder) return;
  $("rename-input").value = folder.name;
  $("rename-error").hidden = true;
  $("rename-dialog").showModal();
});
$("rename-no").addEventListener("click", () => $("rename-dialog").close());
async function saveRename() {
  const folder = selectedFolder();
  try {
    await api("PATCH", "/api/folders/" + folder.id, { name: $("rename-input").value });
    $("rename-dialog").close();
    await loadFolders();
  } catch (error) {
    $("rename-error").hidden = false;
    $("rename-error").textContent = error.message;
  }
}
$("rename-yes").addEventListener("click", saveRename);
$("rename-input").addEventListener("keydown", (event) => { if (event.key === "Enter") saveRename(); });
$("failed-box").addEventListener("toggle", async () => {
  const folder = selectedFolder();
  if (!folder || !$("failed-box").open) return;
  const data = await api("GET", "/api/folders/" + folder.id + "/failed").catch(() => ({ failed: [] }));
  $("failed-list").replaceChildren(...data.failed.map((f) => el("li", { text: f.path + ": " + f.reason })));
});

// ---- connect a folder ------------------------------------------------------------------

function openConnect() {
  state.check = null;
  $("path-input").value = "";
  $("check-result").textContent = "";
  $("connect-details").hidden = true;
  $("cloud-ack").checked = false;
  $("connect-go").disabled = true;
  $("connect-dialog").showModal();
  browseTo("").catch(() => {});
}

async function browseTo(path) {
  let data;
  try {
    data = await api("GET", "/api/browse?path=" + encodeURIComponent(path));
  } catch (error) {
    $("browse-note").textContent = error.message;
    return;
  }
  $("browse-note").textContent = data.entries.length ? "" : "No subfolders here.";
  $("crumbs").replaceChildren(...data.breadcrumbs.map((c) => el("button", { type: "button", class: "link", text: c.name, onclick: () => browseTo(c.path) })));
  const rows = data.entries.map((entry) => el("li", {},
    el("button", { type: "button", class: "link name", text: entry.name, onclick: () => browseTo(entry.path) }),
    entry.blocked ? el("span", { class: "why", text: entry.reason }) : el("span", { class: "why" }),
    el("button", { type: "button", text: "Choose", disabled: entry.blocked, "aria-label": "Choose " + entry.name, onclick: () => checkPath(entry.path) })));
  const here = el("li", {}, el("span", { class: "name", text: "This folder: " + data.path }),
    el("span", { class: "why" }), el("button", { type: "button", text: "Choose", onclick: () => checkPath(data.path) }));
  $("browse-list").replaceChildren(here, ...rows);
  if (data.truncated) $("browse-note").textContent = "Only the first folders are shown; paste a path to pick another.";
}

async function checkPath(path) {
  $("path-input").value = path;
  state.check = null;
  $("connect-details").hidden = true;
  $("connect-go").disabled = true;
  $("check-result").replaceChildren(el("p", { class: "small", text: "Checking…" }));
  let result;
  try {
    result = await api("POST", "/api/folders/check", { path });
  } catch (error) {
    $("check-result").replaceChildren(el("p", { class: "notice error", text: error.message }));
    return;
  }
  if (!result.ok) {
    $("check-result").replaceChildren(el("p", { class: "notice error", text: "Cannot connect this folder: " + result.reason }));
    return;
  }
  state.check = result;
  const kinds = Object.entries(result.by_type).map(([ext, n]) => n + " " + ext).join(", ");
  const lines = [el("p", { text: result.supported_files + " supported files (" + fmtBytes(result.total_bytes) + ")" + (kinds ? ": " + kinds : "") + "." })];
  if (result.oversized.length) {
    lines.push(el("p", { class: "notice warn", text: result.oversized.length + " file(s) are over the size limit and will not be indexed: " + result.oversized.map((f) => f.path + " (" + fmtBytes(f.bytes) + ")").join(", ") }));
  }
  $("check-result").replaceChildren(...lines);
  $("name-input").value = result.name;
  $("connect-details").hidden = false;
  updateConnectButton();
}

function updateConnectButton() {
  $("connect-go").disabled = !(state.check && $("cloud-ack").checked && $("name-input").value.trim());
}
$("cloud-ack").addEventListener("change", updateConnectButton);
$("name-input").addEventListener("input", updateConnectButton);
$("check").addEventListener("click", () => { if ($("path-input").value.trim()) checkPath($("path-input").value.trim()); });
$("path-input").addEventListener("keydown", (event) => { if (event.key === "Enter") $("check").click(); });
$("connect-cancel").addEventListener("click", () => $("connect-dialog").close());
$("connect-go").addEventListener("click", async () => {
  $("connect-go").disabled = true;
  try {
    const folder = await api("POST", "/api/folders", { path: state.check.path, name: $("name-input").value, cloud_ack: $("cloud-ack").checked });
    $("connect-dialog").close();
    state.selected = folder.id;
    announce("Connected " + folder.name + ". Indexing has started.");
    await loadFolders();
  } catch (error) {
    $("check-result").replaceChildren(el("p", { class: "notice error", text: error.message }));
    updateConnectButton();
  }
});
$("connect").addEventListener("click", openConnect);
$("connect-empty").addEventListener("click", openConnect);

// ---- start -------------------------------------------------------------------------------

async function loadInstall() {
  try {
    const info = await api("GET", "/api/settings");
    const list = $("about");
    row(list, "Version", info.version);
    row(list, "Data folder", info.data_dir);
    row(list, "Gemini key", info.keys.gemini ? "configured" : "not set");
    row(list, "Groq key", info.keys.groq ? "configured" : "not set");
  } catch (error) {
    if (error.message !== "session") showBanner("docs-index ui has stopped. Run docs-index ui in Terminal again.");
  }
}

loadInstall();
listen();
