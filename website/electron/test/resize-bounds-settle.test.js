"use strict";

// On X11 a window's "resize" can fire while getContentBounds() still reports
// the previous geometry, and no further event follows once it catches up. A
// tiling window manager sends exactly one configure per layout change, so a
// dashboard window moved to a monitor of another size kept its old-size view:
// clipped on the smaller screen, a blank strip on the larger one. These drive
// the dashboard window and the relay Crew window through that event order with
// a clock under test control.

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");

const { wireDashboardWindow } = require("./_window-harness");
const { openRelayCrewWindow } = require("../relay-crew-window");
const { ENDPOINT, DOMAIN, CREW_URL, TOKEN, fakeDeps } = require("./relay-crew-window-test-helpers");

const LAPTOP = { width: 2866, height: 1754 };
const MONITOR = { width: 3826, height: 2146 };
// Past every settle pass the window arms, so a tick this long runs them all.
const SETTLE_WINDOW_MS = 5000;

async function staleResizeWindow(t) {
  const h = await wireDashboardWindow(t, { platform: "linux" });
  let bounds = MONITOR;
  h.win.getContentBounds = () => ({ x: 0, y: 0, ...bounds });
  // The load's own deferred bounds pass must not be what rescues the view.
  t.mock.timers.tick(SETTLE_WINDOW_MS);
  const set = [];
  h.win._mcView.setBounds = (rect) => set.push({ width: rect.width, height: rect.height });
  // X11's order: the event arrives first, the geometry it describes lands
  // after, and nothing announces that.
  const moveTo = (next) => {
    h.win.emit("resize");
    bounds = next;
  };
  return { h, set, moveTo };
}

describe("dashboard view bounds after a resize", () => {
  it("re-reads the content bounds once a resize's geometry has landed", async (t) => {
    const { set, moveTo } = await staleResizeWindow(t);
    moveTo(LAPTOP);
    assert.deepEqual(set.at(-1), MONITOR, "the synchronous read still sees the old geometry");
    t.mock.timers.tick(SETTLE_WINDOW_MS);
    assert.deepEqual(set.at(-1), LAPTOP);
  });

  it("re-arms the settle on each resize instead of stacking passes", async (t) => {
    const { set, moveTo } = await staleResizeWindow(t);
    for (let i = 0; i < 20; i += 1) moveTo(i % 2 ? MONITOR : LAPTOP);
    const immediate = set.length;
    t.mock.timers.tick(SETTLE_WINDOW_MS);
    const deferred = set.length - immediate;
    assert.equal(immediate, 20, "every resize keeps its synchronous recompute");
    assert.ok(deferred >= 1 && deferred <= 3, `one bounded settle set runs, got ${deferred} passes`);
    assert.deepEqual(set.at(-1), MONITOR);
  });

  it("cancels the pending settle when the window closes", async (t) => {
    const { h, set, moveTo } = await staleResizeWindow(t);
    moveTo(LAPTOP);
    h.win.emit("closed");
    const atClose = set.length;
    t.mock.timers.tick(SETTLE_WINDOW_MS);
    assert.equal(set.length, atClose, "no settle pass runs into a closed window");
  });
});

describe("relay Crew window view bounds after a resize", () => {
  it("re-reads the content bounds once a resize's geometry has landed", (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const f = fakeDeps();
    const handle = openRelayCrewWindow({ endpointId: ENDPOINT, crewUrl: CREW_URL, relayDomain: DOMAIN, getToken: () => TOKEN }, f.deps);
    const [win] = f.windows;
    const [view] = f.views;
    let bounds = MONITOR;
    win.getContentBounds = () => ({ x: 0, y: 0, ...bounds });
    win.emit("resize");
    bounds = LAPTOP;
    assert.deepEqual(view.bounds, { x: 0, y: 0, ...MONITOR }, "the synchronous read still sees the old geometry");
    t.mock.timers.tick(SETTLE_WINDOW_MS);
    assert.deepEqual(view.bounds, { x: 0, y: 0, ...LAPTOP });
    handle.close();
  });
});
