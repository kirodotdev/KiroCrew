"use strict";

// badge:set: every dashboard window's bell reports its own unread count, and
// the dock shows the sum over gateways of each window's latest report. Kept
// out of ipc-registrar.test.js so its channel tests don't grow that file.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");

const { harness } = require("./ipc-registrar-test-helpers");

const MAIN_GATEWAY = "http://localhost:5476";
const OTHER_GATEWAY = "http://localhost:5477";

// A dashboard window's WebContents, with the window it sits in.
function dashboard(id, gateway) {
  const contents = new EventEmitter();
  contents.id = id;
  contents.window = { _mcBackendUrl: gateway };
  return contents;
}

function badgeHarness() {
  const h = harness();
  h.windows.windowForWebContents = (contents) => contents.window;
  h.registrar.registerShell();
  return {
    report: (contents, count) => h.listeners.get("badge:set")({ sender: contents }, count),
    badges: () => h.appCalls.filter(([name]) => name === "setBadgeCount").map(([, count]) => count),
  };
}

test("badge:set adds up windows on different gateways", () => {
  const { report, badges } = badgeHarness();
  const main = dashboard(1, MAIN_GATEWAY);
  const other = dashboard(2, OTHER_GATEWAY);
  report(other, 2);
  report(main, 1);
  report(other, 0);
  assert.deepEqual(badges(), [2, 3, 1]);
});

test("badge:set counts windows on one gateway once, by the latest report", () => {
  const { report, badges } = badgeHarness();
  const main = dashboard(1, MAIN_GATEWAY);
  const second = dashboard(2, MAIN_GATEWAY);
  report(main, 3);
  report(second, 1);
  report(main, 2);
  assert.deepEqual(badges(), [3, 1, 2]);
});

test("a closed window stops counting", () => {
  const { report, badges } = badgeHarness();
  const main = dashboard(1, MAIN_GATEWAY);
  const other = dashboard(2, OTHER_GATEWAY);
  const second = dashboard(3, MAIN_GATEWAY);
  report(main, 0);
  report(other, 2);
  other.emit("destroyed");
  assert.deepEqual(badges(), [0, 2, 0]);
  report(main, 3);
  report(second, 1);
  second.emit("destroyed");
  assert.deepEqual(badges(), [0, 2, 0, 3, 1, 3]);
});

test("a window whose renderer is gone stops counting until it reports again", () => {
  const { report, badges } = badgeHarness();
  const main = dashboard(1, MAIN_GATEWAY);
  const other = dashboard(2, OTHER_GATEWAY);
  report(main, 1);
  report(other, 2);
  other.emit("render-process-gone");
  report(other, 4);
  other.emit("render-process-gone");
  assert.deepEqual(badges(), [1, 3, 1, 5, 1]);
});

test("badge:set clamps each report and the total", () => {
  const { report, badges } = badgeHarness();
  report(dashboard(1, MAIN_GATEWAY), 7.9);
  report(dashboard(2, OTHER_GATEWAY), -3);
  report(dashboard(3, "http://localhost:5478"), 9999);
  assert.deepEqual(badges(), [7, 7, 9999]);
});
