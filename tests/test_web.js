"use strict";
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

async function setup(options = {}) {
  const elements = new Map();
  function element() {
    let markup = "";
    return {
      hidden: true, disabled: false, textContent: "", children: [], events: {},
      get innerHTML() { return markup; },
      set innerHTML(value) { markup = value; if (value === "") this.children.length = 0; },  // like a real element: emptying it removes the children
      addEventListener(name, handler) { this.events[name] = handler; },
      querySelectorAll() { return []; },
      querySelector() { return null; },
      appendChild(child) { this.children.push(child); },
      remove() { this.removed = true; },
      focus() {},
    };
  }
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  let resolveSync, rejectSync;
  const pending = new Promise((resolve, reject) => { resolveSync = resolve; rejectSync = reject; });
  const calls = [];
  const holder = { chat: null, research: null };
  const models = [{ id: "claude-sonnet-5.5", label: "Claude Sonnet 5.5" }, { id: "gpt-5.6-sol", label: "GPT-5.6 Sol" }];
  const ai = options.ai || { enabled: true, available: true, off: false, model: "claude-sonnet-5.5", models, lastError: "" };
  const context = vm.createContext({
    document: {
      getElementById: get, documentElement: {},
      querySelectorAll: () => [], createElement: element,
    },
    localStorage: { getItem: () => "existing-case", setItem() {}, removeItem() {} },
    fetch: async (url, request) => {
      calls.push({ url, request });
      if (url === "/api/wiki/sync") return pending;
      if (url === "/api/chat") return holder.chat;
      if (url === "/api/research") return holder.research;
      if (url.startsWith("/api/upload")) return { ok: true, json: async () => ({ summary: { progress: 0 }, messages: [] }) };
      if (url === "/api/ai/status") return { ok: true, json: async () => ai };
      if (url === "/api/ai/model") return { ok: true, json: async () => ({ ...ai, model: JSON.parse(request.body).model }) };
      return { ok: true, json: async () => ({ transcript: [], pages: 2, knownIssues: 1 }) };
    },
  });
  vm.runInContext(readFileSync(join(__dirname, "..", "web", "app.js"), "utf8"), context);
  await new Promise(setImmediate);
  return { get, context, resolveSync, rejectSync, calls, holder };
}

test("the typing indicator shows while the assistant thinks, AI replies appear at once and suggestions are sent as text", async () => {
  const { get, context, calls, holder } = await setup();
  let finish;
  holder.chat = new Promise((resolve) => { finish = resolve; });
  const sending = vm.runInContext('send("customer has redis on aks", "", "")', context);
  assert.equal(get("typing").hidden, false);
  const started = Date.now();
  finish({ ok: true, json: async () => ({ caseId: "case1", summary: { progress: 1 }, messages: [{ text: "Redis on AKS, so custom metrics.", ai: true,
    quickReplies: [{ label: "Default metrics are fine", value: "say:Default metrics are fine" }] }] }) });
  await sending;
  assert.equal(get("typing").hidden, true);
  assert.ok(Date.now() - started < 300, "an AI reply must not wait for the typing animation");
  assert.match(get("messages").children.at(-1).innerHTML, /Redis on AKS/);
  const buttons = get("quick").children;
  assert.equal(buttons.length, 1);
  holder.chat = { ok: true, json: async () => ({ caseId: "case1", summary: { progress: 1 }, messages: [] }) };
  await buttons[0].events.click();
  const chats = calls.filter((c) => c.url === "/api/chat");
  assert.deepEqual(JSON.parse(chats.at(-1).request.body), { caseId: "case1", message: "Default metrics are fine", action: "" });
});

test("figures of the case are shown as images, and no other image address is ever loaded", async () => {
  const { get, context, holder } = await setup();
  const text = "Visual guide\n\n![Scope map (DAS)](/api/diagram?case=abc1234567&name=scope_map)\n\n![Tracker](https://evil.example/pixel.png)";
  holder.chat = { ok: true, json: async () => ({ caseId: "case1", summary: { progress: 1 }, messages: [{ text, ai: true, quickReplies: [] }] }) };
  await vm.runInContext('send("show the images", "", "")', context);
  const html = get("messages").children.at(-1).innerHTML;
  assert.match(html, /<a class="figure" href="\/api\/diagram\?case=abc1234567&amp;name=scope_map" target="_blank" rel="noopener"><img src="\/api\/diagram\?case=abc1234567&amp;name=scope_map" alt="Scope map \(DAS\)" loading="lazy"><\/a>/);
  assert.doesNotMatch(html, /<img[^>]*evil\.example/);
});

test("the deeper look is added after the plan without blocking the buttons, and is dropped when a new case starts", async () => {
  const { get, context, holder, calls } = await setup();
  holder.chat = { ok: true, json: async () => ({ caseId: "case1", research: true, summary: { progress: 1 },
    messages: [{ text: "Plan", ai: true, quickReplies: [{ label: "Report", value: "report" }] }] }) };
  let finish;
  holder.research = new Promise((resolve) => { finish = resolve; });
  await vm.runInContext('send("redis", "", "")', context);
  const notes = get("messages").children;
  assert.equal(notes.at(-1).className, "msg assistant working");
  assert.equal(get("quick").children.length, 1, "the buttons stay usable while the search runs");
  assert.deepEqual(JSON.parse(calls.find((c) => c.url === "/api/research").request.body), { caseId: "case1" });
  finish({ ok: true, json: async () => ({ messages: [{ text: "**A deeper look at this case**", ai: true, quickReplies: [{ label: "Report", value: "report" }] }] }) });
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  assert.equal(notes.find((n) => n.className === "msg assistant working").removed, true);
  assert.match(notes.at(-1).innerHTML, /A deeper look/);
  assert.equal(get("quick").children.length, 1);

  holder.research = new Promise((resolve) => { finish = resolve; });
  await vm.runInContext('send("redis again", "", "")', context);
  const before = get("messages").children.length;
  vm.runInContext("researchToken++", context);
  finish({ ok: true, json: async () => ({ messages: [{ text: "late result", ai: true }] }) });
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  assert.ok(!get("messages").children.slice(before).some((c) => /late result/.test(c.innerHTML || "")));
});

test("screenshots from the file picker and the clipboard are sent to the evidence upload", async () => {
  const { get, calls } = await setup();
  const picked = { name: "panel.png", size: 2048 };
  await get("file").events.change({ target: { files: [picked], value: "x" } });
  const uploads = () => calls.filter((c) => c.url.startsWith("/api/upload"));
  assert.equal(uploads()[0].url, "/api/upload?case=existing-case&name=panel.png");
  assert.equal(uploads()[0].request.body, picked);
  const pasted = { name: "image.png", size: 1024, type: "image/png" };
  let prevented = false;
  get("input").events.paste({ clipboardData: { files: [pasted] }, preventDefault: () => { prevented = true; } });
  await new Promise(setImmediate);
  assert.equal(prevented, true);
  assert.equal(uploads()[1].url, "/api/upload?case=existing-case&name=image.png");
  get("input").events.paste({ clipboardData: { files: [{ name: "a.txt", type: "text/plain" }] }, preventDefault: () => { throw new Error("text paste must be left alone"); } });
  assert.equal(uploads().length, 2);
});

test("files are only attached until the engineer sends the next message, then they are analyzed with it", async () => {
  const { get, context, calls, holder } = await setup();
  await get("file").events.change({ target: { files: [{ name: "mdsd.err", size: 4096 }, { name: "logs.zip", size: 2048 }], value: "x" } });
  assert.equal(calls.filter((c) => c.url.startsWith("/api/upload")).length, 2);
  assert.equal(calls.filter((c) => c.url === "/api/chat").length, 0, "attaching starts no analysis");
  const tray = get("attachments");
  assert.equal(tray.hidden, false);
  assert.match(tray.innerHTML, /mdsd\.err \(4 KB\)/);
  assert.match(tray.innerHTML, /logs\.zip \(2 KB\)/);
  await tray.events.click({ target: { dataset: { index: "0" } } });
  assert.doesNotMatch(tray.innerHTML, /mdsd\.err/);
  assert.ok(calls.some((c) => c.url === "/api/upload/remove?case=existing-case&name=mdsd.err"));
  holder.chat = { ok: true, json: async () => ({ caseId: "existing-case", summary: { progress: 3 }, messages: [{ text: "scope", ai: true }] }) };
  await vm.runInContext('send("review these", "", "")', context);
  assert.match(get("messages").children.find((m) => m.className === "msg user" && /logs\.zip/.test(m.textContent)).textContent, /📎 logs\.zip \(2 KB\)\nreview these/);
  assert.equal(tray.hidden, true, "the files are consumed by the message");
});

test("the steps in the sidebar are only the ones that took place, in order, with the latest highlighted", async () => {
  const { get, context, holder } = await setup();
  holder.chat = { ok: true, json: async () => ({ caseId: "case1", summary: { steps: ["issue", "files", "scope"], chrome: { step_issue: "Issue", step_files: "Customer files attached", step_scope: "Case scope" } }, messages: [] }) };
  await vm.runInContext('send("redis", "", "")', context);
  assert.equal(get("steps").innerHTML, '<li class="done">Issue</li><li class="done">Customer files attached</li><li class="now">Case scope</li>');
});

test("when the deeper look fails the draft message for the customer is still requested", async () => {
  const { context, holder, calls } = await setup();
  let turns = 0;
  holder.chat = { ok: true, json: async () => ({ caseId: "case1", research: turns++ === 0, summary: { steps: [] }, messages: [{ text: "Plan", ai: true, quickReplies: [] }] }) };
  holder.research = { ok: false, json: async () => { throw new Error("down"); } };
  await vm.runInContext('send("redis", "", "")', context);
  await new Promise(setImmediate);
  await new Promise(setImmediate);
  const chats = calls.filter((c) => c.url === "/api/chat").map((c) => JSON.parse(c.request.body));
  assert.deepEqual(chats.at(-1), { caseId: "case1", message: "", action: "requests" });
});

test("the buttons are never shown twice, even when two sets of messages arrive one after the other", async () => {
  const { get, context } = await setup();
  const set = [{ label: "Show the case scope", value: "scope" }, { label: "Generate the technical report", value: "report" }];
  const play = vm.runInContext("playMessages", context);
  await play([{ text: "Plan", ai: true, quickReplies: set }], false);
  await play([{ text: "Draft", ai: true, quickReplies: set }], true);
  assert.equal(get("quick").children.length, set.length);
});

test("the AI menu lists the models, shows the one in use and switches it", async () => {
  const on = await setup();
  const menu = on.get("aiModel");
  assert.equal(menu.hidden, false);
  assert.equal(on.get("aiStatus").hidden, true);
  assert.equal(menu.value, "claude-sonnet-5.5");
  assert.deepEqual(menu.children.map((o) => o.textContent), ["AI: claude-sonnet-5.5", "AI: gpt-5.6-sol", "AI: off (built-in guide)"]);
  assert.match(menu.className, /ok/);
  menu.events.change({ target: { value: "gpt-5.6-sol" } });
  await new Promise(setImmediate);
  const post = on.calls.find((call) => call.url === "/api/ai/model");
  assert.equal(JSON.parse(post.request.body).model, "gpt-5.6-sol");
  assert.equal(menu.value, "gpt-5.6-sol");
  const off = await setup({ ai: { enabled: false, available: false, off: false, model: "claude-sonnet-5.5", models: [], lastError: "" } });
  assert.match(off.get("aiStatus").textContent, /off/);
  assert.match(off.get("aiStatus").className, /warn/);
  assert.equal(off.get("aiStatus").hidden, false);
  assert.equal(off.get("aiModel").hidden, true);
});

test("case summary displays the detected Arc cluster ID", async () => {
  const { get, context } = await setup();
  vm.runInContext('renderSummary({ platform: "Arc-enabled Kubernetes", clusterId: "/subscriptions/test/resourceGroups/group/providers/Microsoft.Kubernetes/connectedClusters/cluster" })', context);
  assert.match(get("facts").innerHTML, /Arc-enabled Kubernetes/);
  assert.match(get("facts").innerHTML, /Microsoft.Kubernetes\/connectedClusters\/cluster/);
});

test("wiki sync shows progress while pending and restores controls on success", async () => {
  const { get, context, resolveSync } = await setup();
  assert.equal(get("wikiSyncProgress").hidden, true);
  const completion = get("syncBtn").events.click();
  assert.equal(get("wikiSyncProgress").hidden, false);
  assert.equal(get("syncBtn").disabled, true);
  vm.runInContext('applyChrome({ chrome: { syncing: "Synchronizing..." } })', context);
  assert.equal(get("syncBtn").textContent, "Synchronizing...");
  resolveSync({ ok: true, json: async () => ({ pages: 3, knownIssues: 2 }) });
  await completion;
  assert.equal(get("wikiSyncProgress").hidden, true);
  assert.equal(get("syncBtn").disabled, false);
  assert.equal(get("syncBtn").textContent, "Sync wiki");
  assert.match(get("messages").children.at(-1).innerHTML, /3 pages and 2 known issues/);
});

test("wiki sync reports failures and always clears progress", async (t) => {
  for (const kind of ["http", "network", "invalid-json"]) {
    await t.test(kind, async () => {
      const { get, resolveSync, rejectSync } = await setup();
      const completion = get("syncBtn").events.click();
      if (kind === "network") rejectSync(new Error("Connection lost"));
      else resolveSync({
        ok: kind !== "http",
        json: async () => {
          if (kind === "invalid-json") throw new Error("Invalid JSON");
          return { error: "Wiki sync failed: sign in first" };
        },
      });
      await completion;
      assert.equal(get("wikiSyncProgress").hidden, true);
      assert.equal(get("syncBtn").disabled, false);
      assert.match(get("messages").children.at(-1).innerHTML, /Something went wrong: /);
      assert.match(get("messages").children.at(-1).innerHTML,
        /Connection lost|Invalid JSON|Wiki sync failed: sign in first/);
    });
  }
});
