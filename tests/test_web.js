"use strict";
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

async function setup(options = {}) {
  const elements = new Map();
  function element() {
    return {
      hidden: true, disabled: false, textContent: "", innerHTML: "", children: [], events: {},
      addEventListener(name, handler) { this.events[name] = handler; },
      querySelectorAll() { return []; },
      appendChild(child) { this.children.push(child); },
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
  const holder = { chat: null };
  const ai = options.ai || { enabled: true, model: "claude-sonnet-5.5", lastError: "" };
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
      if (url.startsWith("/api/upload")) return { ok: true, json: async () => ({ summary: { progress: 0 }, messages: [] }) };
      if (url === "/api/ai/status") return { ok: true, json: async () => ai };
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

test("the AI badge shows which assistant answers", async () => {
  const on = await setup();
  assert.equal(on.get("aiStatus").textContent, "AI: claude-sonnet-5.5");
  assert.match(on.get("aiStatus").className, /ok/);
  const off = await setup({ ai: { enabled: false, model: "claude-sonnet-5.5", lastError: "" } });
  assert.match(off.get("aiStatus").textContent, /off/);
  assert.match(off.get("aiStatus").className, /warn/);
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
