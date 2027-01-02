/**
 * The crop window closes with the pet it was opened for.
 *
 * It loads its page from the crew the pet shows and holds a capture grant for that
 * crew's origin. When the pet moves to another crew, or the reconcile tears Mochi
 * down, a crop window left behind (hidden, if its page never asked to be shown)
 * would keep that page and its grant alive, and the shortcut would do nothing
 * because a crop window is already open.
 *
 * index.js cannot be imported (it boots Electron), so a source guard asserts that
 * both teardown branches of the reconcile close the crop window next to the pet.
 */
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const MAIN = fs.readFileSync(path.join(__dirname, "..", "index.js"), "utf8");
const CLOSE_SNIP = 'require("./snipWindow").closeSnipWindow();';

function branch(startMarker, endMarker) {
  const start = MAIN.indexOf(startMarker);
  assert.ok(start !== -1, `index.js no longer has: ${startMarker}`);
  const end = MAIN.indexOf(endMarker, start);
  assert.ok(end !== -1, `index.js no longer has: ${endMarker}`);
  return MAIN.slice(start, end);
}

test("the disable / hosted teardown closes the crop window", () => {
  const body = branch('if (state === "hosted" ||', "return RECONCILE_IDLE;");
  assert.ok(body.includes("closePetWindow();"));
  assert.ok(body.includes(CLOSE_SNIP), "a crop window must not outlive a disabled pet");
});

test("an instance switch closes the crop window with the pet", () => {
  const body = branch("if (switched) {", "mochiPanelAutoOpened = false;");
  assert.ok(body.includes("closePetWindow();"));
  assert.ok(body.includes(CLOSE_SNIP), "a crop window opened for the old crew must close on a switch");
});
