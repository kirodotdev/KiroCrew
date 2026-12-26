"use strict";
// update:set-auto-download, the window's copy of the Update overnight switch:
// only a window showing the main window's gateway, on this computer, can set
// the app's value.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const overnight = require("../runtime/update/overnight");
const { harness } = require("./ipc-registrar-test-helpers");

test("update:set-auto-download keeps no value a remote crew's or another port's window sends", async () => {
  const h = harness();
  h.registerUpdater(h.registrar);
  const main = { fake: "main-window" };
  const crew = { fake: "remote-crew-window" };
  const other = { fake: "other-local-port-window" };
  const frame = (url) => ({ url });
  const mainSender = { id: "main-sender" };
  const crewSender = { id: "crew-sender" };
  const otherSender = { id: "other-sender" };
  const windowsBySender = new Map([[mainSender, main], [crewSender, crew], [otherSender, other]]);
  h.windows.getMainWindow = () => main;
  h.windows.windowForWebContents = (sender) => windowsBySender.get(sender) || null;
  h.windows.security.isGatewayLocalForWindow = (win) => win === main || win === other;
  const set = h.handlers.get("update:set-auto-download");
  // The harness's gateway does not answer, so the value a window sends is all there is.
  assert.equal((await set({ sender: crewSender, senderFrame: frame("http://localhost:5478/settings") }, true)).ok, true);
  assert.equal(overnight.overnightPreference(h.store), false, "the crew's switch is not this app's");
  await set({ sender: otherSender, senderFrame: frame("http://localhost:5490/settings") }, true);
  assert.equal(overnight.overnightPreference(h.store), false, "another local port's switch is not this app's");
  await set({ sender: mainSender, senderFrame: frame("http://localhost:5476/settings") }, true);
  assert.equal(overnight.overnightPreference(h.store), true, "the main window's value is kept");
});

test("a local gateway this app did not start is read with the borrowed session cookie over the session's network stack", async () => {
  // The gateway pins the window's session to the loopback address it signed in
  // from; Node's fetch can reach `localhost` over the other family and be refused.
  const nodeFetch = globalThis.fetch;
  const nodeCalls = [];
  globalThis.fetch = async (url) => { nodeCalls.push(url); throw new Error("Node fetch carries no borrowed cookie"); };
  try {
    const netCalls = [];
    const h = harness({
      fetchGatewayAuth: async () => ({ value: "borrowed", viaCookie: true }),
      cookieHeader: (_url, value) => `mc_token_5476=${value}`,
      netFetch: async (url, init) => {
        netCalls.push([url, init.headers.Cookie]);
        return { status: 200, json: async () => ({ overnight_update: true, overnight_update_tz: "UTC" }) };
      },
    });
    const main = { fake: "main-window" };
    h.windows.getMainWindow = () => main;
    h.windows.security.isGatewayLocalForWindow = (win) => win === main;
    h.registerUpdater(h.registrar);
    for (let i = 0; i < 50 && !overnight.overnightPreference(h.store); i++) await new Promise((r) => setImmediate(r));
    assert.equal(overnight.overnightPreference(h.store), true, "the gateway's switch is read");
    assert.deepEqual(netCalls[0], ["http://localhost:5476/api/update/auto", "mc_token_5476=borrowed"]);
    assert.deepEqual(nodeCalls, [], "the borrowed cookie never goes over Node's fetch");
  } finally {
    globalThis.fetch = nodeFetch;
  }
});
