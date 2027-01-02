/**
 * The chat panel on a start that nobody waits for (opened-behind.js).
 *
 * The panel opens once by itself in every run, on top and with the keyboard. After a plain
 * quit that put an update in, the app comes back while the person does something else, so
 * that one panel stays away.
 *
 * index.js cannot be imported (it boots Electron), so the step that opens the panel is cut
 * out of it and run with stand-ins.
 */
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const read = (...parts) => fs.readFileSync(path.join(__dirname, "..", ...parts), "utf8").replace(/\r\n/g, "\n");
const INDEX = read("index.js");

function cut(from, to) {
  const start = INDEX.indexOf(from);
  const end = INDEX.indexOf(to, start);
  assert.ok(start !== -1 && end !== -1, `index.js no longer has: ${from}`);
  return INDEX.slice(start, end);
}

/** The panels that each tick opens. Before a tick named "switched", the pet moves to another crew. */
function panels(openedBehind, ticks) {
  const context = {
    mochiPanelAutoOpened: false,
    openedBehind,
    mochiPetBaseUrl: "http://localhost:1",
    mochiPetToken: "",
    opened: 0,
    require: () => ({ isPanelWindowOpen: () => false, openPanelWindow: () => { context.opened += 1; } }),
  };
  vm.createContext(context);
  const step = cut("  if (!mochiPanelAutoOpened) {", "  // Bind (or rebind) the user's accelerators");
  return ticks.map((tick) => {
    if (tick === "switched") context.mochiPanelAutoOpened = false;
    context.opened = 0;
    vm.runInContext(step, context);
    return context.opened;
  });
}

test("the panel opens by itself once in a run, and again after a move to another crew", () => {
  assert.deepEqual(panels(false, ["first", "next", "switched"]), [1, 0, 1]);
});

test("a start that nobody waits for leaves the first panel out, and no later one", () => {
  assert.deepEqual(panels(true, ["first", "next", "switched"]), [0, 0, 1]);
});

test("somebody who turns Mochi on later in that run sees the panel", () => {
  assert.ok(cut('if (state === "hosted" ||', "return RECONCILE_IDLE;").includes("openedBehind = false;"));
});

test("main.js tells Mochi about such a start", () => {
  assert.ok(INDEX.includes("openedBehind = deps.openedBehind === true;"));
  const main = read("..", "main.js");
  const call = main.slice(main.indexOf("  initMochi({"));
  assert.ok(call.slice(0, call.indexOf("\n  });")).includes("\n    openedBehind,\n"));
});
