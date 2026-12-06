"use strict";
const $ = (id) => document.getElementById(id);
const messagesEl = $("messages"), typingEl = $("typing"), quickEl = $("quick"), inputEl = $("input"), sendBtn = $("send"), stepsEl = $("steps");
let caseId = localStorage.getItem("escalationCaseId") || null;
let busy = false;
let ui = {};
const t = (key, fallback) => (ui[key] !== undefined ? ui[key] : fallback);

function applyChrome(summary) {
  if (!summary || !summary.chrome) return;
  ui = summary.chrome;
  document.documentElement.lang = summary.language || "en";
  document.documentElement.dir = summary.rtl ? "rtl" : "ltr";
  document.title = ui.page_title || document.title;
  document.querySelectorAll("[data-i18n]").forEach((el) => { if (ui[el.dataset.i18n]) el.textContent = ui[el.dataset.i18n]; });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => { if (ui[el.dataset.i18nTitle]) el.title = ui[el.dataset.i18nTitle]; });
  document.querySelectorAll("[data-i18n-placeholder]").forEach((el) => { if (ui[el.dataset.i18nPlaceholder]) el.placeholder = ui[el.dataset.i18nPlaceholder]; });
  if ($("syncBtn").disabled) $("syncBtn").textContent = t("syncing", "Syncing...");
  renderAttachments();
}

const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

function inline(text) {
  let t = esc(text);
  t = t.replace(/`([^`]+)`/g, "<code>$1</code>");
  t = t.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  t = t.replace(/(^|[\s(])_([^_\n]+)_(?=[\s).,:;]|$)/g, "$1<em>$2</em>");
  t = t.replace(/!\[([^\]]*)\]\((\/api\/diagram\?[^)\s]+)\)/g, '<a class="figure" href="$2" target="_blank" rel="noopener"><img src="$2" alt="$1" loading="lazy"></a>');
  t = t.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return t;
}

function markdown(text) {
  const lines = text.split("\n");
  const out = [];
  let list = null, para = [];
  const flushPara = () => { if (para.length) { out.push("<p>" + para.map(inline).join("<br>") + "</p>"); para = []; } };
  const closeList = () => { if (list) { out.push("</" + list + ">"); list = null; } };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith("```")) {
      flushPara(); closeList();
      const code = [];
      i++;
      while (i < lines.length && !lines[i].startsWith("```")) { code.push(lines[i]); i++; }
      out.push('<div class="codewrap"><button type="button" class="copy">' + esc(t("copy", "Copy")) + '</button><pre><code>' + esc(code.join("\n")) + "</code></pre></div>");
      continue;
    }
    const bullet = line.match(/^\s*[-*]\s+(.*)$/), number = line.match(/^\s*\d+\.\s+(.*)$/);
    if (bullet || number) {
      flushPara();
      const kind = bullet ? "ul" : "ol";
      if (list !== kind) { closeList(); out.push("<" + kind + ">"); list = kind; }
      out.push("<li>" + inline((bullet || number)[1]) + "</li>");
    } else if (!line.trim()) {
      flushPara(); closeList();
    } else if (/^\s{2,}\S/.test(line) && list) {
      out[out.length - 1] = out[out.length - 1].replace(/<\/li>$/, "<br>" + inline(line.trim()) + "</li>");
    } else {
      closeList(); para.push(line);
    }
  }
  flushPara(); closeList();
  return out.join("");
}

function addMessage(role, text) {
  const div = document.createElement("div");
  div.className = "msg " + role;
  if (role === "user") div.textContent = text; else div.innerHTML = markdown(text);
  if (div.querySelector("img")) div.classList.add("wide");
  div.querySelectorAll(".copy").forEach((b) => b.addEventListener("click", () => {
    navigator.clipboard.writeText(b.nextElementSibling.innerText).then(() => { b.textContent = t("copied", "Copied"); setTimeout(() => (b.textContent = t("copy", "Copy")), 1500); });
  }));
  messagesEl.appendChild(div);
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function playMessages(messages, keepReplies) {
  if (!keepReplies) quickEl.innerHTML = "";
  for (const m of messages) {
    if (!m.ai) {
      typingEl.hidden = false;
      messagesEl.scrollTop = messagesEl.scrollHeight;
      await sleep(Math.min(1400, 350 + m.text.length * 1.2));
      typingEl.hidden = true;
    }
    addMessage("assistant", m.text);
  }
  const last = messages[messages.length - 1];
  if (last && last.quickReplies && last.quickReplies.length) {
    quickEl.innerHTML = "";  // never show two sets of buttons, whatever order the messages arrive in
    last.quickReplies.forEach((q) => {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = q.label;
      b.addEventListener("click", () => {
        if (q.value === "restart") return startNewCase();
        if (q.value.startsWith("say:")) return send(q.value.slice(4), "", "");
        send("", q.value, q.label);
      });
      quickEl.appendChild(b);
    });
  }
}

function renderSummary(s) {
  applyChrome(s);
  stepsEl.innerHTML = (s.steps || []).map((key, i, all) => '<li class="' + (i === all.length - 1 ? "now" : "done") + '">' + esc(t("step_" + key, key)) + "</li>").join("");
  const rows = [[t("label_scenario", "Scenario"), s.scenario], [t("label_platform", "Platform"), s.platform], [t("label_default_metrics", "Default metrics"), s.defaultMetrics],
    [t("label_cluster_id", "Cluster ID"), s.clusterId || s.aksId], [t("label_workspace", "Workspace"), s.amwId],
    [t("label_metrics", "Metrics"), (s.metrics || []).join(", ")], [t("label_jobs", "Jobs"), (s.jobs || []).join(", ")], [t("label_findings", "Findings analyzed"), s.findings ? String(s.findings) : ""]];
  $("facts").innerHTML = rows.filter((r) => r[1]).map((r) => "<dt>" + esc(r[0]) + "</dt><dd>" + esc(r[1]) + "</dd>").join("");
  $("causes").innerHTML = (s.topCauses || []).length
    ? s.topCauses.map((c) => "<li>" + esc(c.title) + "</li>").join("")
    : '<li class="muted">' + esc(t("not_enough", "Not enough information yet.")) + "</li>";
}

async function api(payload) {
  const res = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Request failed");
  return data;
}

let researchToken = 0;

// Second step of the first analysis: the plan is already on screen; the deeper look (public docs and wiki) is added when ready.
async function runResearch() {
  const token = ++researchToken, id = caseId;
  const note = document.createElement("div");
  note.className = "msg assistant working";
  note.textContent = t("researching", "Looking into the public documentation and the wiki for this case...");
  messagesEl.appendChild(note);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  try {
    const res = await fetch("/api/research", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ caseId: id }) });
    const data = await res.json();
    note.remove();
    if (token !== researchToken || id !== caseId) return;
    if (!res.ok) throw new Error(data.error || "Request failed");
    if (data.summary) renderSummary(data.summary);
    if (data.messages.length) await playMessages(data.messages, false);
  } catch (error) {
    note.remove();
    if (token === researchToken && id === caseId) send("", "requests", "");  // the draft message for the customer must not depend on the deeper look
  }
}

async function send(text, action, label) {
  if (busy) return;
  busy = true; sendBtn.disabled = true;
  let research = false;
  const files = action ? [] : attachments.slice();
  try {
    const sizeKb = (f) => Math.max(1, Math.round(f.size / 1024)) + " KB";
    const shown = [files.map((f) => "📎 " + f.name + " (" + sizeKb(f) + ")").join("\n"), text || label].filter(Boolean).join("\n");
    if (shown) addMessage("user", shown.length > 1500 ? shown.slice(0, 1500) + "\n" + t("characters_sent", "... ({n} characters sent)").replace("{n}", shown.length) : shown);
    quickEl.innerHTML = "";
    typingEl.hidden = false;
    messagesEl.scrollTop = messagesEl.scrollHeight;
    const data = await api({ caseId, message: text || "", action: action || "" });
    if (files.length) { attachments.length = 0; renderAttachments(); }
    typingEl.hidden = true;
    caseId = data.caseId; localStorage.setItem("escalationCaseId", caseId);
    renderSummary(data.summary);
    await playMessages(data.messages);
    research = !!data.research;
  } catch (error) {
    typingEl.hidden = true;
    addMessage("assistant", t("error_prefix", "Something went wrong: ") + error.message);
  } finally {
    busy = false; sendBtn.disabled = false; inputEl.focus(); aiStatus();
  }
  if (research) runResearch();
}

async function startNewCase() {
  researchToken++;
  caseId = null; localStorage.removeItem("escalationCaseId");
  messagesEl.innerHTML = ""; quickEl.innerHTML = "";
  await send("", "", "");
}

$("composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = inputEl.value.trim();
  if (!text && !attachments.length) return;
  inputEl.value = "";
  send(text, "", "");
});
inputEl.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("composer").requestSubmit(); } });

// Files the customer provided are only attached here; they are analyzed together with the engineer's next message.
const attachments = [];
const trayEl = $("attachments");

function renderAttachments() {
  trayEl.hidden = !attachments.length;
  const remove = esc(t("remove_attachment", "Remove"));
  trayEl.innerHTML = attachments.map((f, i) => '<span class="chip"><span class="chip-name">' + esc(f.name) + " (" + Math.max(1, Math.round(f.size / 1024)) + ' KB)</span>' +
    '<button type="button" class="chip-x" data-index="' + i + '" title="' + remove + '" aria-label="' + remove + '">×</button></span>').join("");
  inputEl.placeholder = attachments.length
    ? t("attach_placeholder", "Files attached. Tell me what to do with them, then press Send.")
    : t("input_placeholder", "Type here. Enter to send, Shift+Enter for a new line.");
}

async function attachFile(file) {
  if (!caseId) return;
  try {
    const res = await fetch("/api/upload?case=" + encodeURIComponent(caseId) + "&name=" + encodeURIComponent(file.name),
      { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Upload failed");
    const same = attachments.findIndex((a) => a.name === file.name);
    if (same >= 0) attachments.splice(same, 1);
    attachments.push({ name: file.name, size: file.size });
    renderAttachments();
  } catch (error) {
    addMessage("assistant", t("error_prefix", "Something went wrong: ") + error.message);
  }
}

trayEl.addEventListener("click", async (e) => {
  const index = e.target && e.target.dataset ? e.target.dataset.index : undefined;
  if (index === undefined || !attachments[index]) return;
  const [gone] = attachments.splice(Number(index), 1);
  renderAttachments();
  try { await fetch("/api/upload/remove?case=" + encodeURIComponent(caseId) + "&name=" + encodeURIComponent(gone.name), { method: "POST" }); } catch (error) { /* the next message re-checks the list */ }
});

$("file").addEventListener("change", async (e) => {
  const picked = [...(e.target.files || [])];
  e.target.value = "";
  for (const file of picked) await attachFile(file);
});
inputEl.addEventListener("paste", (e) => {
  const image = [...(e.clipboardData ? e.clipboardData.files : [])].find((f) => f.type.startsWith("image/"));
  if (!image) return;
  e.preventDefault();
  attachFile(image);
});
$("newBtn").addEventListener("click", startNewCase);

async function aiStatus(restore = true) {
  try {
    const s = await (await fetch("/api/ai/status")).json();
    renderAi(s);
    const saved = restore && localStorage.getItem("aiModel");
    const wanted = saved && s.available && saved !== (s.off ? "off" : s.model) && (saved === "off" || s.models.some((m) => m.id === saved));
    if (wanted) await chooseModel(saved);
  } catch (e) { $("aiStatus").hidden = false; $("aiModel").hidden = true; $("aiStatus").textContent = "AI: unavailable"; }
}
function renderAi(s) {
  const badge = $("aiStatus"), menu = $("aiModel");
  const working = s.enabled && !s.lastError;
  badge.hidden = !!s.available;
  menu.hidden = !s.available;
  if (!s.available) {
    badge.textContent = "AI: off (built-in guide)";
    badge.className = "badge warn";
    badge.title = "The built-in rule-based conversation is used (the GitHub Copilot CLI was not found or AI is switched off)";
    return;
  }
  menu.innerHTML = "";
  for (const m of s.models.concat([{ id: "off", label: "off (built-in guide)" }])) {
    const option = document.createElement("option");
    option.value = m.id;
    option.textContent = m.id === "off" ? "AI: " + m.label : "AI: " + m.id;
    menu.appendChild(option);
  }
  menu.value = s.off ? "off" : s.model;
  menu.className = "badge model " + (working || s.off ? "ok" : "warn");
  menu.title = s.off ? "The built-in rule-based conversation is used" : (s.lastError || "Conversation by " + s.model + " through the GitHub Copilot CLI. Choose another model here.");
}
async function chooseModel(id) {
  try {
    const response = await fetch("/api/ai/model", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model: id }) });
    if (response.ok) { localStorage.setItem("aiModel", id); renderAi(await response.json()); } else { await aiStatus(false); }
  } catch (e) { await aiStatus(false); }
}
$("aiModel").addEventListener("change", (e) => chooseModel(e.target.value));
async function wikiStatus() {
  try {
    const s = await (await fetch("/api/wiki/status")).json();
    const el = $("wikiStatus");
    el.textContent = s.pages ? t("wiki_cache", "wiki cache: {pages} pages, {issues} known issues").replace("{pages}", s.pages).replace("{issues}", s.knownIssues) : t("wiki_empty", "wiki cache empty");
    el.className = "badge " + (s.pages ? "ok" : "warn");
  } catch (e) { $("wikiStatus").textContent = t("wiki_unavailable", "wiki: unavailable"); }
}
$("syncBtn").addEventListener("click", async () => {
  const btn = $("syncBtn"); btn.disabled = true; btn.textContent = t("syncing", "Syncing...");
  $("wikiSyncProgress").hidden = false;
  try {
    const res = await fetch("/api/wiki/sync", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || res.statusText);
    addMessage("assistant", t("wiki_refreshed", "Wiki cache refreshed: {pages} pages and {issues} known issues.").replace("{pages}", data.pages).replace("{issues}", data.knownIssues));
  } catch (error) {
    addMessage("assistant", t("error_prefix", "Something went wrong: ") + error.message);
  } finally {
    $("wikiSyncProgress").hidden = true;
    btn.disabled = false; btn.textContent = t("sync_wiki", "Sync wiki"); wikiStatus();
  }
});

(async function init() {
  wikiStatus();
  aiStatus();
  if (caseId) {
    try {
      const res = await fetch("/api/case?case=" + caseId);
      if (res.ok) {
        const data = await res.json();
        if (data.summary) renderSummary(data.summary);
        data.transcript.forEach((m) => addMessage(m.role, m.text));
        quickEl.innerHTML = "";
        return;
      }
    } catch (e) { /* fall through to a new case */ }
    caseId = null; localStorage.removeItem("escalationCaseId");
  }
  send("", "", "");
})();
