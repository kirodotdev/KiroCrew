const { readFileSync: readSource } = require("./source-with-owners");
"use strict";

// Issue 29949: the native questions one share asks (askNative). The menu path
// that runs them on the desktop host is connected-computers-desktop.js, tested
// in connected-computers-desktop.test.js; the store-to-connection mapping is
// instancesFromStore, tested in connected-computers-host.test.js.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const MODULE_PATH = path.join(__dirname, "..", "connected-computers.js");
const MODULE_SOURCE = readSource(MODULE_PATH, "utf8");
const { MAX_MCP_PROMPTS, askNative } = require(MODULE_PATH);

function fakeDialog({ confirm = 0, folder = ["/home/u/proj"], canceled = false, mcpAnswers = [] } = {}) {
  const shown = [];
  const answers = [confirm, ...mcpAnswers];
  return {
    shown,
    // Electron's own signature: an optional parent window, then the options.
    showMessageBox: async (win, opts) => {
      shown.push({ kind: "message", opts: opts || win });
      return { response: answers.shift() ?? 1 };
    },
    showOpenDialog: async (win, opts) => {
      shown.push({ kind: "open", opts: opts || win });
      return { canceled, filePaths: canceled ? [] : folder };
    },
  };
}

const SERVERS = [{ name: "notes", refused: "" }, { name: "browser", refused: "needs a network" }];

test("B02: confirm + folder answers with that root and only the ticked tool", async () => {
  const dialog = fakeDialog({ mcpAnswers: [0] });
  const out = await askNative("Work crew", SERVERS, { dialog, window: null });
  assert.deepEqual(out, { root: "/home/u/proj", mcp: ["notes"] });
  assert.match(dialog.shown[0].opts.detail, /Work crew/);
  // A refused server is never offered as a tick.
  assert.ok(!dialog.shown.some((s) => s.kind === "message" && /browser/.test(s.opts.message || "")));
});

test("B02: cancel on the confirm box or the folder picker answers nothing", async () => {
  for (const dialog of [fakeDialog({ confirm: 1 }), fakeDialog({ canceled: true })]) {
    assert.equal(await askNative("Work crew", SERVERS, { dialog, window: null }), null);
  }
});

test("B13: no HTTP path and no internal secret are used for consent", () => {
  assert.doesNotMatch(MODULE_SOURCE, /X-Internal-Secret|fetch\(|\/api\/connected-computers/);
});

test("the native offer limit matches the protocol's exposed-server limit", () => {
  const protocol = readSource(path.join(__dirname, "..", "..", "..", "src", "kiro_crew",
    "connected_computers", "protocol.py"), "utf8");
  const limit = protocol.match(/^MAX_EXPOSED_MCP: Final\[int\] = (\d+)$/m);
  assert.ok(limit, "the protocol must declare its exposed-server limit");
  assert.equal(MAX_MCP_PROMPTS, Number(limit[1]));
});

test("the native dialog can approve the full limit and offers no excess server", async () => {
  const servers = Array.from({ length: MAX_MCP_PROMPTS + 1 }, (_, i) => ({
    name: `server-${i}`, refused: "",
  }));
  const dialog = fakeDialog({ mcpAnswers: Array(MAX_MCP_PROMPTS + 1).fill(0) });
  const result = await askNative("Work crew", servers, { dialog, window: null });
  assert.deepEqual(result.mcp, servers.slice(0, MAX_MCP_PROMPTS).map((s) => s.name));
  assert.equal(dialog.shown.filter((s) => s.kind === "message").length, MAX_MCP_PROMPTS + 1);
});

test("Windows: an unfenced describe warns that commands reach files outside the folder", async () => {
  const { UNFENCED_DETAIL } = require(MODULE_PATH);
  const host = fakeHost({
    replies: { describe: { ...DESCRIBED, confinement: { plan: "windows-none", fenced: false } } },
  });
  const dialog = fakeDialog({ confirm: 1 });
  const out = await shareFromDashboard("work-crew", deps(dialog, host));
  assert.deepEqual(out, { ok: false, error: "cancelled" });
  // Cancelled at the warning: nothing was shared.
  assert.deepEqual(host.calls.map((c) => c.op), ["describe"]);
  const first = dialog.shown[0].opts;
  assert.equal(first.type, "warning");
  // Cancel is the default answer when nothing keeps commands in the folder.
  assert.equal(first.defaultId, 1);
  assert.match(first.detail, /Work crew/);
  assert.ok(first.detail.includes(UNFENCED_DETAIL));
  assert.match(first.detail, /any file your account can/);
});

test("a fenced or older describe keeps the folder-only wording", async () => {
  const { FENCED_DETAIL } = require(MODULE_PATH);
  for (const confinement of [{ plan: "macos-seatbelt", fenced: true }, undefined]) {
    const dialog = fakeDialog({ confirm: 1 });
    await askNative("Work crew", [], { dialog, window: null }, confinement);
    const first = dialog.shown[0].opts;
    assert.equal(first.type, "question");
    assert.equal(first.defaultId, 0);
    assert.ok(first.detail.includes(FENCED_DETAIL));
  }
});
