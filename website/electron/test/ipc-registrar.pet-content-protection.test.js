"use strict";

// pet-content-protection:get/set answer the main window's own dashboard, the
// same check the other Settings > General desktop rows take, so the row also
// works on a main window connected to a remote gateway. The refusal sweep over
// every main-window setting channel is in ipc-registrar.test.js.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { harness } = require("./ipc-registrar-test-helpers");

test("pet-content-protection channels read and write the setting for the main window's dashboard", async () => {
  // A main window on a configured remote gateway: the local-dashboard gate would refuse it.
  const h = harness({ wslGatewayLocal: false, primaryPortOwner: "foreign" });
  const main = { fake: "main-window", _mcBackendUrl: "http://localhost:5476" };
  h.windows.getMainWindow = () => main;
  h.windows.windowForWebContents = () => main;
  h.registrar.registerShell();
  const frame = { url: "http://localhost:5476/settings/general" };
  const event = { sender: { id: "main-view", mainFrame: frame }, senderFrame: frame };

  assert.equal(await h.handlers.get("pet-content-protection:get")(event), true);
  assert.equal(await h.handlers.get("pet-content-protection:set")(event, false), false);
  assert.deepEqual(
    h.windowCalls.filter(([name]) => name.startsWith("petContentProtection.")),
    [["petContentProtection.get"], ["petContentProtection.set", false]],
  );
});
