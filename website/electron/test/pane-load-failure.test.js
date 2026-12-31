"use strict";

// pane-load-failure.js: telling the dashboard which pane failed to load.

const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");

const { PANE_LOAD_FAILED_CHANNEL, relayPaneLoadFailures } = require("../pane-load-failure");

// A dashboard with one pane frame (process 7, routing 2); the pane holds a
// frame of its own (routing 9), which is not a direct child of the dashboard.
function fakeDashboard() {
  const contents = new EventEmitter();
  contents.sent = [];
  contents.send = (channel, url) => contents.sent.push([channel, url]);
  contents.mainFrame = { frames: [{ processId: 7, routingId: 2 }] };
  relayPaneLoadFailures(contents);
  return contents;
}

test("relays a pane's failed load and nothing else", () => {
  const contents = fakeDashboard();
  const url = "http://localhost:7778/chat?slot=a";
  contents.emit("did-fail-load", {}, -27, "ERR_BLOCKED_BY_RESPONSE", url, false, 7, 2);
  contents.emit("did-fail-load", {}, -3, "ERR_ABORTED", url, false, 7, 2);
  contents.emit("did-fail-load", {}, -102, "ERR_CONNECTION_REFUSED", "http://localhost:7778/sandbox-doc/x", false, 7, 9);
  contents.emit("did-fail-load", {}, -102, "ERR_CONNECTION_REFUSED", "http://localhost:5476/", true, 7, 1);
  assert.deepEqual(contents.sent, [[PANE_LOAD_FAILED_CHANNEL, url]]);
});
