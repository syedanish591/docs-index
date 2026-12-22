"use strict";
// All server text goes in with textContent, never as HTML.

const banner = document.getElementById("banner");
const status = document.getElementById("status");

function showBanner(text) {
  banner.textContent = text;
  banner.hidden = false;
}

function addRow(list, name, value) {
  const term = document.createElement("dt");
  term.textContent = name;
  const detail = document.createElement("dd");
  detail.textContent = value;
  list.append(term, detail);
}

async function loadSettings() {
  let response;
  try {
    response = await fetch("/api/settings", { credentials: "same-origin" });
  } catch {
    showBanner("docs-index ui has stopped. Run docs-index ui in Terminal again.");
    return;
  }
  if (response.status === 401) {
    const body = await response.json();
    showBanner(body.message);
    return;
  }
  if (!response.ok) {
    showBanner("The app answered with an error (" + response.status + ").");
    return;
  }
  const info = await response.json();
  const list = document.getElementById("about");
  addRow(list, "Version", info.version);
  addRow(list, "Data folder", info.data_dir);
  addRow(list, "Gemini key", info.keys.gemini ? "configured" : "not set");
  addRow(list, "Groq key", info.keys.groq ? "configured" : "not set");
  status.textContent = "Ready.";
}

loadSettings();
