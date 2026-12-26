"use strict";

// The bridge that signs the dashboard back in before the session banner: the
// renderer passes nothing, a sender the local-dashboard gate refuses (or a frame
// inside the window) never reaches the mint, the token goes only into the
// sender's own session, and the page gets two booleans back.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const { registerSignInAgain, NOT_SIGNED_IN } = require("../sign-in-again");

const BACKEND = "http://localhost:5476";
const PRELOAD_SOURCE = fs.readFileSync(path.join(__dirname, "..", "preload.js"), "utf8");
const MODULE_SOURCE = fs.readFileSync(path.join(__dirname, "..", "sign-in-again.js"), "utf8");

function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  };
}

function harness({ gate = async () => {}, mint = async () => "minted-token", reply = jsonResponse(200, { token_accepted: true, owner_ok: true }) } = {}) {
  const handlers = new Map();
  const calls = { mint: [], fetch: [] };
  registerSignInAgain({
    ipcMain: { handle: (channel, fn) => handlers.set(channel, fn) },
    assertLocalDashboard: gate,
    backendUrl: BACKEND,
    mintLocalToken: async (url) => {
      calls.mint.push(url);
      return mint(url);
    },
  });
  const mainFrame = { url: `${BACKEND}/chat` };
  const sender = {
    destroyed: false,
    isDestroyed() { return this.destroyed; },
    mainFrame,
    session: {
      fetch: async (url, options) => {
        calls.fetch.push({ url, options });
        return typeof reply === "function" ? reply() : reply;
      },
    },
  };
  const invoke = (extra = {}) =>
    handlers.get("dashboard:sign-in-again")({ sender, senderFrame: mainFrame, ...extra });
  return { handlers, calls, invoke, sender };
}

test("the preload bridge is one call with no argument, withheld from remote windows", () => {
  assert.match(
    PRELOAD_SOURCE,
    /if \(!REMOTE_GATEWAY\) contextBridge\.exposeInMainWorld\("desktopSignInAPI", \{\s*signInAgain:\s*\(\)\s*=>\s*ipcRenderer\.invoke\("dashboard:sign-in-again"\),\s*\}\);/,
  );
  assert.match(MODULE_SOURCE, /ipcMain\.handle\("dashboard:sign-in-again",\s*async\s*\(event\)\s*=>/);
});

test("a sender the local-dashboard gate refuses never reaches the mint", async () => {
  const gated = [];
  const h = harness({
    gate: async (_event, channel) => {
      gated.push(channel);
      throw new Error(`${channel} is restricted to the local dashboard`);
    },
  });
  await assert.rejects(() => h.invoke(), { message: "dashboard:sign-in-again is restricted to the local dashboard" });
  assert.deepEqual(gated, ["dashboard:sign-in-again"]);
  assert.deepEqual(h.calls.mint, []);
  assert.deepEqual(h.calls.fetch, []);
});

test("mints for the dashboard origin, exchanges in the sender's session, and answers only two booleans", async () => {
  const h = harness();
  const answer = await h.invoke();
  assert.deepEqual(answer, { tokenAccepted: true, ownerOk: true });
  assert.deepEqual(h.calls.mint, [BACKEND]);
  assert.equal(h.calls.fetch.length, 1);
  const sent = new URL(h.calls.fetch[0].url);
  assert.equal(sent.origin, BACKEND);
  assert.equal(sent.pathname, "/api/auth/me");
  assert.equal(sent.searchParams.get("token"), "minted-token");
  assert.ok(!JSON.stringify(answer).includes("minted-token"));
});

test("a burst from one window shares one mint", async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const h = harness({ mint: async () => { await gate; return "t"; } });
  const pending = [h.invoke(), h.invoke(), h.invoke()];
  release();
  const answers = await Promise.all(pending);
  assert.equal(h.calls.mint.length, 1);
  assert.equal(h.calls.fetch.length, 1);
  for (const a of answers) assert.deepEqual(a, { tokenAccepted: true, ownerOk: true });
  await h.invoke();
  assert.equal(h.calls.mint.length, 2, "a later ask, after the first settled, mints again");
});

test("no token, a throwing mint, a refusal or a transport failure all answer not signed in", async () => {
  const cases = [
    harness({ mint: async () => "" }),
    harness({ mint: async () => { throw new Error("boom"); } }),
    harness({ reply: jsonResponse(403, { error: "Token required" }) }),
    harness({ reply: () => { throw new Error("socket hang up"); } }),
    harness({ reply: jsonResponse(200, { token_accepted: false, owner_ok: true }) }),
  ];
  const expected = [NOT_SIGNED_IN, NOT_SIGNED_IN, NOT_SIGNED_IN, NOT_SIGNED_IN, { tokenAccepted: false, ownerOk: true }];
  for (const [i, h] of cases.entries()) {
    assert.deepEqual(await h.invoke(), expected[i], `case ${i}`);
  }
  assert.deepEqual(cases[0].calls.fetch, [], "no token, no exchange");
});

test("only the window's top document may ask; a frame inside it gets no mint", async () => {
  const h = harness();
  assert.deepEqual(await h.invoke({ senderFrame: { url: `${BACKEND}/app-frame/x` } }), NOT_SIGNED_IN);
  assert.deepEqual(await h.invoke({ senderFrame: null }), NOT_SIGNED_IN);
  assert.deepEqual(h.calls.mint, []);
});

test("a window destroyed while the mint ran is not exchanged into", async () => {
  let h;
  h = harness({ mint: async () => { h.sender.destroyed = true; return "t"; } });
  assert.deepEqual(await h.invoke(), NOT_SIGNED_IN);
  assert.deepEqual(h.calls.fetch, []);
});
