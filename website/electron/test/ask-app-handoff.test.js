// The Ask app's decisions (native/ask-app/handoff.h), driven without AppKit:
// a small C harness reads one event per line and prints what the header
// answers. main.m does what those answers say; when it hides, when it opens
// the ask link and the quit link, and when it quits is decided here. ask-app-packaging.test.js
// pins how main.m wires each answer.
const { describe, it, before, after } = require("node:test");
const assert = require("node:assert/strict");
const child_process = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ASK_APP_DIR = path.join(__dirname, "..", "native", "ask-app");
const CAN_COMPILE =
  process.platform !== "win32" && child_process.spawnSync("sh", ["-c", "command -v cc"]).status === 0;

const HARNESS = String.raw`
#include <stdio.h>
#include <string.h>
#include "handoff.h"

static void print(AskActions a, const AskHandOff *s) {
  printf("{\"hide\":%d,\"yieldTo\":%d,\"armHandOff\":%d,\"cancelHandOff\":%d,\"openAsk\":%d,"
         "\"armWait\":%d,\"watch\":%d,\"quit\":%d,\"openQuit\":%d,\"replyQuit\":%d,"
         "\"person\":%d,\"watched\":%d}\n",
         a.hide, a.yieldTo, a.armHandOff, a.cancelHandOff, a.openAsk, a.armWait, a.watch,
         a.quit, a.openQuit, a.replyQuit, s->person, s->watched);
}

int main(void) {
  AskHandOff s = {0};
  char line[128];
  while (fgets(line, sizeof line, stdin)) {
    char ev[32] = {0};
    int x = 0, y = 0, z = 0;
    if (sscanf(line, "%31s %d %d %d", ev, &x, &y, &z) < 1) continue;
    AskActions a;
    if (!strcmp(ev, "front")) a = AskFrontAtLaunch(&s, x, y, z);
    else if (!strcmp(ev, "launched")) a = AskLaunched(&s, x != 0);
    else if (!strcmp(ev, "activated")) a = AskActivated(&s);
    else if (!strcmp(ev, "resigned")) a = AskResignedActive(&s);
    else if (!strcmp(ev, "fallback")) a = AskHandOffFallback(&s);
    else if (!strcmp(ev, "other")) a = AskOtherApp(&s, x, y != 0);
    else if (!strcmp(ev, "otherEnded")) a = AskOtherAppEnded(&s, x);
    else if (!strcmp(ev, "running")) a = AskContainerRunning(&s, x);
    else if (!strcmp(ev, "ended")) a = AskContainerEnded(&s);
    else if (!strcmp(ev, "wait")) a = AskWaitOver(&s, x);
    else if (!strcmp(ev, "quitAsked")) a = AskQuitAsked(&s, x);
    else if (!strcmp(ev, "quitTold")) a = AskQuitTold(&s);
    else { printf("unknown event %s\n", ev); return 2; }
    print(a, &s);
  }
  return 0;
}
`;

const NONE = {
  hide: 0,
  yieldTo: 0,
  armHandOff: 0,
  cancelHandOff: 0,
  openAsk: 0,
  armWait: 0,
  watch: 0,
  quit: 0,
  openQuit: 0,
  replyQuit: 0,
};

describe("the Ask app's hand-off and end", { skip: CAN_COMPILE ? false : "needs a C compiler" }, () => {
  let dir;
  let harness;

  before(() => {
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "ask-handoff-"));
    harness = path.join(dir, "handoff");
    const built = child_process.spawnSync(
      "cc",
      ["-std=c11", "-Wall", "-Wextra", "-Werror", "-I", ASK_APP_DIR, "-x", "c", "-", "-o", harness],
      { input: HARNESS, encoding: "utf8", timeout: 60_000 },
    );
    assert.equal(built.status, 0, built.stderr);
  });

  after(() => {
    if (dir) fs.rmSync(dir, { recursive: true, force: true });
  });

  /** What handoff.h answers to each of *events*, in order, as { actions, person, watched }. */
  function drive(...events) {
    const done = child_process.spawnSync(harness, [], {
      input: events.join("\n") + "\n",
      encoding: "utf8",
      timeout: 30_000,
    });
    assert.equal(done.status, 0, done.stdout + done.stderr);
    return done.stdout
      .trimEnd()
      .split("\n")
      .map((line) => {
        const { person, watched, ...actions } = JSON.parse(line);
        return { actions, person, watched };
      });
  }
  const only = (fields) => ({ ...NONE, ...fields });

  describe("the hand-off", () => {
    it("hides on launch and gives activation back to the app the person was in", () => {
      const [, , activated] = drive("other 42 0", "launched 1", "activated");
      assert.deepEqual(activated.actions, only({ hide: 1, yieldTo: 42, armHandOff: 1 }));
    });

    it("gives activation up when no app the person was in is known", () => {
      const [, activated] = drive("launched 1", "activated");
      assert.deepEqual(activated.actions, only({ hide: 1, yieldTo: 0, armHandOff: 1 }));
    });

    it("never gives activation to the containing app", () => {
      const [, , , activated] = drive("other 42 0", "other 7 1", "launched 1", "activated");
      assert.equal(activated.actions.yieldTo, 42);
    });

    it("forgets an app the person was in once it ended", () => {
      const [, , , activated] = drive("other 42 0", "otherEnded 42", "launched 1", "activated");
      assert.equal(activated.actions.yieldTo, 0);
    });

    // "front B A P": main() read B before the check-in, applicationWillFinishLaunching:
    // read A, and this app is pid P.
    it("on a LaunchServices launch, gives activation back to the app in front before the check-in", () => {
      // The Dock, Finder, Spotlight and `open` bring the app forward as it checks in:
      // as it finishes launching the front app is this one, and the person's app's
      // deactivation was posted before any observer existed.
      for (const reads of ["front 42 5 5", "front 42 0 5"]) {
        const [front, , activated] = drive(reads, "launched 1", "activated");
        assert.deepEqual(front.actions, NONE, reads);
        assert.equal(front.person, 42, reads);
        assert.deepEqual(activated.actions, only({ hide: 1, yieldTo: 42, armHandOff: 1 }), reads);
      }
    });

    it("gives activation up at launch when no other app was in front", () => {
      for (const reads of ["front 0 5 5", "front 5 5 5", "front 0 0 5", "front 5 0 5"]) {
        const [front, , activated] = drive(reads, "launched 1", "activated");
        assert.equal(front.person, 0, reads);
        assert.deepEqual(activated.actions, only({ hide: 1, yieldTo: 0, armHandOff: 1 }), reads);
      }
    });

    it("keeps the app in front as it finishes launching when nothing brought this app forward", () => {
      assert.equal(drive("front 42 42 5", "launched 1", "activated")[2].actions.yieldTo, 42);
      // The later read is the newer one: the person changed apps in between.
      assert.equal(drive("front 42 43 5", "launched 1", "activated")[2].actions.yieldTo, 43);
      assert.equal(drive("front 0 43 5", "launched 1", "activated")[2].actions.yieldTo, 43);
    });

    it("lets a later activation follow the apps the person used after the launch", () => {
      // The warm path: the workspace's notices name the app, as before any launch read.
      const out = drive(
        "front 42 5 5",
        "launched 1",
        "activated",
        "resigned",
        "other 77 0",
        "activated",
        "resigned",
        "other 42 0",
        "otherEnded 42",
        "activated",
      );
      assert.equal(out[2].actions.yieldTo, 42);
      assert.deepEqual(out[5].actions, only({ hide: 1, yieldTo: 77, armHandOff: 1 }));
      assert.equal(out[9].actions.yieldTo, 0, "an app the person was in that ended is forgotten");
    });

    it("opens the ask link on resign-active, once", () => {
      const [, , resigned, fallback, again] = drive("launched 1", "activated", "resigned", "fallback", "resigned");
      assert.deepEqual(resigned.actions, only({ cancelHandOff: 1, openAsk: 1, armWait: 1 }));
      assert.deepEqual(fallback.actions, NONE);
      assert.deepEqual(again.actions, NONE);
    });

    it("opens the ask link from the fallback when the app is never resigned", () => {
      const [, , fallback, resigned] = drive("launched 1", "activated", "fallback", "resigned");
      assert.deepEqual(fallback.actions, only({ cancelHandOff: 1, openAsk: 1, armWait: 1 }));
      assert.deepEqual(resigned.actions, NONE);
    });

    it("opens nothing on a resign-active that no activation owed", () => {
      const [, resigned, fallback] = drive("launched 1", "resigned", "fallback");
      assert.deepEqual(resigned.actions, NONE);
      assert.deepEqual(fallback.actions, NONE);
    });

    it("hands off again on every activation", () => {
      const out = drive("launched 1", "activated", "resigned", "activated", "fallback");
      assert.equal(out[3].actions.hide, 1);
      assert.equal(out[4].actions.openAsk, 1);
    });
  });

  describe("the end", () => {
    it("quits at launch when there is no containing app, and does nothing after", () => {
      const [launched, activated, fallback] = drive("launched 0", "activated", "fallback");
      assert.equal(launched.actions.quit, 1);
      assert.deepEqual(activated.actions, NONE);
      assert.deepEqual(fallback.actions, NONE);
    });

    it("watches a containing app that runs at launch and quits as soon as it exits, after a hand-off too", () => {
      const out = drive("launched 1", "running 7", "activated", "resigned", "ended");
      assert.deepEqual(out[1].actions, only({ watch: 7 }));
      assert.equal(out[3].actions.openAsk, 1);
      assert.equal(out[3].actions.armWait, 0, "a watched app needs no check");
      assert.equal(out[4].actions.quit, 1);
    });

    it("watches a containing app the hand-off started, and quits when it exits", () => {
      const out = drive("launched 1", "activated", "resigned", "running 9", "wait 9", "ended");
      assert.equal(out[2].actions.armWait, 1);
      assert.deepEqual(out[3].actions, only({ watch: 9 }));
      assert.deepEqual(out[4].actions, NONE, "already watched");
      assert.equal(out[5].actions.quit, 1);
    });

    it("quits when the containing app exits after the check found it running", () => {
      // The proof's orphan: the check passed, and the exit came later.
      const out = drive("launched 1", "activated", "resigned", "wait 9", "ended");
      assert.deepEqual(out[3].actions, only({ watch: 9 }));
      assert.equal(out[4].actions.quit, 1);
    });

    it("quits at the check when the containing app never started", () => {
      const out = drive("launched 1", "activated", "resigned", "wait 0");
      assert.equal(out[3].actions.quit, 1);
    });

    it("hides and opens nothing once the containing app is gone", () => {
      const out = drive("launched 1", "running 7", "ended", "activated", "fallback", "resigned");
      for (const step of out.slice(3)) assert.deepEqual(step.actions, NONE);
    });

  });

  // "quitAsked P": applicationShouldTerminate:, with the containing app running as P (0 for none).
  describe("the person's Quit", () => {
    it("tells a running containing app with the quit link first, and quits once that open answered", () => {
      const out = drive("launched 1", "running 7", "activated", "resigned", "quitAsked 7", "quitTold", "quitTold");
      assert.deepEqual(out[4].actions, only({ cancelHandOff: 1, openQuit: 1 }), "the quit waits for the open");
      assert.deepEqual(out[5].actions, only({ replyQuit: 1 }));
      assert.deepEqual(out[6].actions, NONE, "the open's answer and the fallback let the quit go on once");
    });

    it("tells a containing app the hand-off started, once it runs, though it is not watched yet", () => {
      const out = drive("launched 1", "activated", "resigned", "quitAsked 9");
      assert.equal(out[3].watched, 0);
      assert.deepEqual(out[3].actions, only({ cancelHandOff: 1, openQuit: 1 }));
    });

    it("opens nothing when no containing app runs, since the link would start it", () => {
      for (const events of [
        ["launched 1", "activated", "resigned", "quitAsked 0"],
        ["launched 1", "running 7", "quitAsked 0"],
      ]) {
        const out = drive(...events);
        assert.deepEqual(out[out.length - 1].actions, only({ cancelHandOff: 1 }), events.join(", "));
        assert.deepEqual(drive(...events, "quitTold").pop().actions, NONE, "and has no quit to let go on");
      }
    });

    it("asks nothing more on its own quit, once the containing app is gone or was never there", () => {
      assert.deepEqual(drive("launched 1", "running 7", "ended", "quitAsked 7")[3].actions, NONE);
      assert.deepEqual(drive("launched 0", "quitAsked 0")[1].actions, NONE);
    });

    it("hides, hands off and quits again for nothing once the Quit has begun", () => {
      const out = drive("launched 1", "running 7", "activated", "quitAsked 7", "resigned", "fallback", "activated", "ended", "wait 7");
      assert.equal(out[3].actions.cancelHandOff, 1, "an ask link still owed is dropped");
      for (const step of out.slice(4)) assert.deepEqual(step.actions, NONE);
    });
  });
});
