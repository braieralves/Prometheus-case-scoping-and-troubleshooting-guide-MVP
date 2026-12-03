"use strict";
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

async function setup() {
  const elements = new Map();
  function element() {
    return {
      hidden: true, disabled: false, textContent: "", innerHTML: "", children: [], events: {},
      addEventListener(name, handler) { this.events[name] = handler; },
      querySelectorAll() { return []; },
      appendChild(child) { this.children.push(child); },
    };
  }
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  let resolveSync, rejectSync;
  const pending = new Promise((resolve, reject) => { resolveSync = resolve; rejectSync = reject; });
  const context = vm.createContext({
    document: {
      getElementById: get, documentElement: {},
      querySelectorAll: () => [], createElement: element,
    },
    localStorage: { getItem: () => "existing-case" },
    fetch: async (url) => {
      if (url === "/api/wiki/sync") return pending;
      return { ok: true, json: async () => ({ transcript: [], pages: 2, knownIssues: 1 }) };
    },
  });
  vm.runInContext(readFileSync(join(__dirname, "..", "web", "app.js"), "utf8"), context);
  await new Promise(setImmediate);
  return { get, context, resolveSync, rejectSync };
}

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
