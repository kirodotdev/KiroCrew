// Each of the feed lane's phases changes only through its transition(), which
// throws on a move the lane never makes (runtime/update/lane-phases.js). The
// update suites drive every move the lane does make; this pins the refusal.
const { test } = require("node:test");
const assert = require("node:assert");

const { createPhase } = require("../runtime/update/lane-phases");

test("lane phase moves: an impossible move throws and keeps the value, and staying put is not a move", () => {
  const quitPath = createPhase("quitPath");
  quitPath.transition("idle");
  quitPath.transition("holding");
  quitPath.transition("idle");
  quitPath.transition("installing");
  // A second quit-time install starting while the first one's install runs.
  assert.throws(() => quitPath.transition("holding"), /impossible quitPath move: installing -> holding/);
  assert.strictEqual(quitPath.value, "installing");

  const check = createPhase("check");
  // Only a check in flight can be given up on.
  assert.throws(() => check.transition("abandoned-by-quit"), /impossible check move: idle -> abandoned-by-quit/);
  assert.strictEqual(check.value, "idle");
});
