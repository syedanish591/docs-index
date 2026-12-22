"use strict";
// All text from the server is put into the page with textContent, never as HTML.
const $ = (id) => document.getElementById(id);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};
const LABELS = { full: "Full answer", partial: "Partial answer", none: "Not found" };
let busy = false;

async function api(path, options) {
  const response = await fetch(path, options);
  let body = null;
  try { body = await response.json(); } catch (e) { /* not JSON */ }
  return { ok: response.ok, status: response.status, body };
}

function badge(kind, text) { return el("span", "badge " + kind, text); }

function renderResult(data) {
  const box = $("result");
  box.replaceChildren();
  const card = el("div", "card");
  card.appendChild(badge(data.status, LABELS[data.status] || "Not found"));
  const origin = { example: "prepared answer", cache: "cached answer", live: "live answer" }[data.source];
  if (origin) card.appendChild(el("span", "meta", " " + origin + (data.answered_by ? " by " + data.answered_by : "")));
  card.appendChild(el("p", "answer", data.answer));
  const cites = data.citations || [];
  if (cites.length) {
    card.appendChild(el("h2", null, "Citations (quotes checked against the source)"));
    const list = el("ul", "cites");
    cites.forEach((c) => {
      const item = el("li", "cite");
      const open = el("button", null, c.file + (c.location ? " › " + c.location : ""));
      open.type = "button";
      open.addEventListener("click", () => showSource(c, open));
      item.appendChild(open);
      (c.quotes || []).forEach((q) => {
        const quote = el("blockquote");
        quote.appendChild(el("span", "tick", "✓ verified quote: "));
        quote.appendChild(document.createTextNode("“" + q + "”"));
        item.appendChild(quote);
      });
      list.appendChild(item);
    });
    card.appendChild(list);
  } else if (data.status === "none") {
    card.appendChild(el("p", "meta", "No passage in the indexed documents answers this."));
  }
  box.appendChild(card);
  box.setAttribute("aria-busy", "false");
}

function renderNotice(kind, message) {
  const box = $("result");
  box.replaceChildren();
  const card = el("div", "card");
  card.appendChild(badge("limit", kind));
  card.appendChild(el("p", "answer", message));
  box.appendChild(card);
  box.setAttribute("aria-busy", "false");
}

function words(text) { return text.split(/\s+/).filter(Boolean); }
function escapeRegExp(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }

async function showSource(cite, opener) {
  const panel = $("source");
  panel.hidden = false;
  $("source-where").textContent = "Loading…";
  $("source-text").replaceChildren();
  const r = await api("/api/source/" + encodeURIComponent(cite.chunk_id));
  if (!r.ok) { $("source-where").textContent = "The source could not be loaded."; return; }
  const text = r.body.text;
  $("source-where").textContent = r.body.file + (r.body.location ? " › " + r.body.location : "") +
    (r.body.truncated ? " (shortened)" : "");
  const target = $("source-text");
  let at = -1, length = 0;
  for (const q of cite.quotes || []) {
    const parts = words(q).map(escapeRegExp);
    if (!parts.length) continue;
    const m = new RegExp(parts.join("\\s+")).exec(text);
    if (m) { at = m.index; length = m[0].length; break; }
  }
  if (at < 0) { target.textContent = text; }
  else {
    target.appendChild(document.createTextNode(text.slice(0, at)));
    const mark = el("mark", null, text.slice(at, at + length));
    target.appendChild(mark);
    target.appendChild(document.createTextNode(text.slice(at + length)));
    mark.scrollIntoView({ block: "nearest" });
  }
  $("source-close").onclick = () => { panel.hidden = true; opener.focus(); };
  panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function ask(question) {
  if (busy) return;
  busy = true;
  $("ask").disabled = true;
  const box = $("result");
  box.setAttribute("aria-busy", "true");
  box.replaceChildren(el("p", "spinner", "Searching the documents and checking the quotes…"));
  $("source").hidden = true;
  try {
    const r = await api("/api/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
    if (r.ok) renderResult(r.body);
    else if (r.status === 429) renderNotice("Demo limit reached", (r.body && r.body.message) || "Please try again tomorrow.");
    else if (r.status === 400) renderNotice("Check the question", (r.body && r.body.message) || "That question cannot be used.");
    else renderNotice("Try again later", (r.body && r.body.message) || "The demo could not answer right now.");
  } catch (e) {
    renderNotice("Network problem", "Could not reach the server. Check your connection and try again.");
  } finally {
    busy = false;
    $("ask").disabled = false;
  }
}

function renderAbout(info) {
  const a = info.about || {};
  const holder = $("about-numbers");
  holder.replaceChildren();
  if (a.rows) {
    const table = el("table");
    const caption = el("caption", "small", a.caption || "Evaluation");
    caption.style.textAlign = "left";
    table.appendChild(caption);
    a.rows.forEach(([name, value]) => {
      const tr = el("tr");
      tr.appendChild(el("th", null, name));
      tr.appendChild(el("td", null, value));
      table.appendChild(tr);
    });
    holder.appendChild(table);
  }
  if (info.index) {
    $("about-index").textContent = info.index.documents + " documents, " + info.index.chunks +
      " passages, embedding model " + info.index.model + ".";
  }
  if (info.limits) {
    $("about-limits").textContent = "Each visitor can ask " + info.limits.answers_per_visitor_per_day +
      " new questions a day; prepared examples and repeated questions are free. When the demo's daily " +
      "quota is used up it says so and the examples keep working.";
  }
  if (info.repo) $("repo").href = info.repo;
}

async function init() {
  const info = await api("/api/info");
  if (info.ok) {
    renderAbout(info.body);
    const list = $("examples");
    (info.body.examples || []).forEach((q) => {
      const item = el("li");
      const b = el("button", null, q);
      b.type = "button";
      b.addEventListener("click", () => { $("question").value = q; updateCount(); ask(q); });
      item.appendChild(b);
      list.appendChild(item);
    });
    if (!info.body.live) renderNotice("Examples only", "Live questions are switched off right now; the examples still work.");
  }
}

function updateCount() { $("count").textContent = $("question").value.length; }
$("question").addEventListener("input", updateCount);
$("question").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("ask-form").requestSubmit(); }
});
$("ask-form").addEventListener("submit", (e) => { e.preventDefault(); ask($("question").value); });
$("about-toggle").addEventListener("click", () => {
  const panel = $("about");
  panel.hidden = !panel.hidden;
  $("about-toggle").setAttribute("aria-expanded", String(!panel.hidden));
});
init();
