"use strict";

// The driver of ota-test.yml (scripts/ota-drive.js) against a page that is loaded anew while the
// update runs, as the app does with it once when it has no built dashboard.

const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");

const { inDashboard, waitForState } = require("../scripts/ota-drive.js");

const DASHBOARD = "http://localhost:5476/";
const SHELL = "file:///Applications/KiroCrew.app/Contents/Resources/app.asar/loading.html";

/**
 * An app with one page and a clock that only a pause moves on. `plan` names what happens at
 * which second. The app answers a check with the state it is in, like feed-lane.js.
 */
function makeApp(plan) {
  let seconds = 0;
  let page = null;
  let state = "found";
  const asked = [];
  const app = {
    asked,
    load(href) {
      const listeners = [];
      const updateAPI = {
        onState: (cb) => { listeners.push(cb); },
        check: async () => { app.emit(state); },
        relaunch: async () => { asked.push(href); return { ok: href === DASHBOARD }; },
      };
      page = { listeners, context: vm.createContext({ window: { updateAPI }, location: { href } }) };
    },
    is(next) { state = next; },
    emit(next) { state = next; for (const cb of page.listeners) cb({ state, version: "1.0.1" }); },
    away() { page = null; },
  };
  app.load(DASHBOARD);
  return Object.assign(app, {
    now: () => seconds * 1000,
    async pause(ms) {
      for (const end = seconds + ms / 1000; seconds < end;) { seconds += 1; if (plan[seconds]) plan[seconds](app); }
    },
    async run(_ws, expression) {
      if (!page) throw new Error("Inspected target navigated or closed");
      return { value: await vm.runInContext(expression, page.context) };
    },
  });
}

test("a state that came while the page was away is found in the page that follows", async () => {
  const app = makeApp({
    2: (a) => a.emit("downloading"),
    5: (a) => a.load(SHELL),
    7: (a) => a.away(),
    // It was downloaded meanwhile: no page has heard it.
    12: (a) => { a.is("downloaded"); a.load(DASHBOARD); },
  });
  const hit = await waitForState("ws", ["downloaded"], 60_000, app);
  assert.equal(hit.version, "1.0.1");
  assert.ok(app.now() < 20_000, `after ${app.now()} ms`);
});

test("a page that stays keeps one record and is asked once", async () => {
  const seen = [];
  const app = makeApp({ 4: (a) => a.emit("downloading"), 8: (a) => a.emit("downloaded") });
  const run = async (ws, expression) => { const r = await app.run(ws, expression); seen.push(r.value); return r; };
  await waitForState("ws", ["downloaded"], 60_000, { ...app, run });
  assert.deepEqual(JSON.parse(seen.at(-1)).map((s) => s.state), ["found", "downloading", "downloaded"]);
});

test("Restart now waits for the dashboard, because the shell in its place is refused", async () => {
  const app = makeApp({ 6: (a) => a.load(DASHBOARD) });
  app.load(SHELL);
  const r = await inDashboard("ws", "window.updateAPI.relaunch()", 60_000, { ...app, once: true });
  assert.deepEqual({ ...r.value }, { ok: true });
  assert.deepEqual(app.asked, [DASHBOARD]);
});

test("a quit that takes the page away is not asked for again, everything else is", async () => {
  let runs = 0;
  const run = async () => { runs += 1; if (runs === 1) throw new Error("socket closed"); return { value: "answer" }; };
  const app = makeApp({});
  await assert.rejects(inDashboard("ws", "0", 60_000, { ...app, run, once: true }), /socket closed/);
  assert.equal(runs, 1);
  runs = 0;
  assert.equal((await inDashboard("ws", "0", 60_000, { ...app, run })).value, "answer");
  assert.equal(runs, 2);
});

test("a dashboard that never comes back, a state that never comes and an updater's error each end the run by name", async () => {
  const gone = makeApp({});
  gone.load(SHELL);
  await assert.rejects(inDashboard("ws", "0", 5000, gone), /the dashboard did not come back/);
  await assert.rejects(waitForState("ws", ["downloaded"], 5000, makeApp({})), /"downloaded" not reached/);
  const failing = makeApp({ 2: (a) => a.emit("error") });
  await assert.rejects(waitForState("ws", ["downloaded"], 60_000, failing), /updater reported error/);
});
