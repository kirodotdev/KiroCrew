"use strict";

// macOS and Linux: after an update the app finds an OLDER Kiro Crew gateway
// already serving its own data folder. The app may stop that gateway when it
// holds this data folder's gateway.lock, is the one listener, is the same
// release family and no service manager runs it. Then the app replaces it by
// itself. It asks only when work is running (or the gateway cannot say), with
// one two-button dialog and no Terminal command.
//
// These tests pin behaviour and data, never the dialog's words.

const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert");

const { createHolderDecision } = require("../runtime/gateway/holder-decision");

// The app runs from one folder, the old gateway from another install tree, so
// the bundle-path checks (isCurrentBundleGateway, previousManagedVersionFolder)
// do not see it: only this home's lock does.
const APP_RESOURCES = "/Users/u/Library/Application Support/App/runtime/0.14.0/Kiro Crew.app/Contents/Resources";
const OLD_GATEWAY_COMMAND =
  "/Users/u/.tools/kirocrew/0.13.1/payload/Kiro Crew.app/Contents/Resources/backend-dist/"
  + "kirocrew-backend-arm64/bin/python3.12 -s -m kiro_crew gateway --no-open --port 5476";
// A gateway from this app's own bundle: older, but proven only by its path.
const BUNDLE_GATEWAY_COMMAND = `${APP_RESOURCES}/backend-dist/bin/python3.12 -m kiro_crew gateway --port 5476`;
const OLD_PID = 4242;

const NEW_PID = 5151;

// `idle` is what each kind of idle ask answers (plain, commit, release).
// `respond` picks the dialog's answer from its options. The port stop frees
// the port unless told it fails. `orphan` makes the
// holder a macOS orphan (parent PID 1, no launchd job) instead of a gateway
// with a live parent that only this home's lock proves. `replaceAfter` names
// an event after which a new gateway of the app's own version holds the port.
// `stallAfter` names an event after which the app's clock jumps `stallMs`
// ahead, `stalls` times: the app was held up there while the gateway kept
// running. `remoteHost` configures a remote crew on the app's port.
// `takenDuringStop` makes the port stop fail because a new gateway of the
// app's own version took the port after the app's last check (the CLI's
// pinned stop refuses it).
function olderHomeGateway({
  idle = {},
  respond = () => 0,
  owner = "kirocrew",
  gatewayVersion = "0.13.1",
  lockHolder = OLD_PID,
  command = OLD_GATEWAY_COMMAND,
  portStopWorks = true,
  orphan = false,
  replaceAfter = "",
  stallAfter = "",
  stallMs = 121_000,
  stalls = 1,
  remoteHost = "",
  group = null,
  takenDuringStop = false,
} = {}) {
  // A committed idle answer counts no cron run unless a test says otherwise.
  const answers = {
    plain: { state: "idle" }, commit: { state: "idle", cronClaims: 0 }, release: { state: "released" }, ...idle,
  };
  const events = [];
  const dialogs = [];
  const statuses = [];
  const ownership = [];
  const port = { held: true, pid: OLD_PID };
  const logs = [];
  const stopPids = [];
  const clock = { ms: 5_000, stallsLeft: stalls };
  const record = (event) => {
    events.push(event);
    if (event === replaceAfter) port.pid = NEW_PID;
    if (event === stallAfter && clock.stallsLeft > 0) {
      clock.stallsLeft -= 1;
      clock.ms += stallMs;
    }
  };
  const makeDecision = () => createHolderDecision({
    app: { isPackaged: true, getVersion: () => "0.14.0" },
    store: { get: (key) => (key === "remoteHosts" && remoteHost ? { 5476: { host: remoteHost } } : undefined) },
    dialog: {
      async showMessageBox(options) {
        dialogs.push(options);
        record("dialog");
        return { response: respond(options) };
      },
    },
    path: path.posix,
    processObj: { platform: "darwin", resourcesPath: APP_RESOURCES, env: {} },
    port: 5476,
    isWindows: false,
    log: (line) => logs.push(line),
    quitting: () => false,
    mainWindow: () => null,
    sendStatus: (text) => statuses.push(text),
    setTimeoutFn: (fn) => setImmediate(fn),
    getRunLocalGateway: () => true,
    setGatewayOwnership: (value) => ownership.push(value),
    probeGatewayPortOwner: async () => owner,
    probeGatewayPortBinding: async () => (port.held ? "bound" : "free"),
    snapshotGatewayPortPids: async () => (port.held ? [port.pid] : []),
    psCommand: async () => command,
    // Without `orphan`, a live parent: only the home lock proves this gateway.
    psPpid: async (pid) => (orphan && pid === OLD_PID ? "1" : "900"),
    // `pgid tpgid`. By default the gateway leads its own group with no
    // terminal (a detached start). `group` replaces that answer for the gateway;
    // the parent 900 leads group 900.
    psGroup: async (pid) => (pid === 900 ? "900 0" : group ?? `${pid} 0`),
    isLaunchdJob: async () => false,
    sameHomeGatewayPid: async () => (!port.held ? 0 : port.pid === OLD_PID ? lockHolder : port.pid),
    probeLockHolderPid: async () => ({ verdict: "captured", pid: lockHolder }),
    async askGatewayIdle(options = {}) {
      const kind = options.commit ? "commit" : options.release ? "release" : "plain";
      assert.ok(!(options.commit && options.release), "one flag per ask");
      record(`idle:${kind}`);
      return answers[kind];
    },
    async runPortStop(judgedPid) {
      record("port-stop");
      stopPids.push(judgedPid);
      if (takenDuringStop) {
        port.pid = NEW_PID;
        return false;
      }
      if (portStopWorks) port.held = false;
      return portStopWorks;
    },
    async runGatewayStop() { throw new Error("an older gateway is stopped through its port, not its pid"); },
    waitForPortFree: async () => !port.held,
    waitForIncumbentExit: async () => "exited",
    // A replacement holder is the app's own version, so it is simply reused.
    fetchHealthInfo: async () => ({ app: "kirocrew", version: port.pid === OLD_PID ? gatewayVersion : "0.14.0" }),
    fetchGatewayReadiness: async () => "ready",
    resolveFamilyConflict: async () => "family",
    now: () => clock.ms,
  });
  const decision = makeDecision();
  const stops = () => events.filter((event) => event === "port-stop");
  const idleAsks = () => events.filter((event) => event.startsWith("idle:"));
  // The log lines about a release, which is all the app does with its answer.
  const releaseLogs = () => logs.filter((line) => /release/.test(line));
  return { decision, makeDecision, events, dialogs, statuses, ownership, stops, stopPids, idleAsks, releaseLogs };
}

const BUSY = { state: "busy", turns: 2, background: 1 };

function assertOneTwoButtonDialog(dialogs) {
  assert.strictEqual(dialogs.length, 1, "one dialog");
  assert.strictEqual(dialogs[0].buttons.length, 2, "two buttons, no Quit");
  assert.strictEqual(dialogs[0].defaultId, 0, "stopping is the default");
  assert.strictEqual(dialogs[0].cancelId, 1, "Escape keeps the old gateway");
  assert.match(dialogs[0].message, /0\.14\.0/, "names the app's version");
  assert.match(dialogs[0].message, /0\.13\.1/, "names the old gateway's version");
  assert.doesNotMatch(`${dialogs[0].message}\n${dialogs[0].detail}`, /kirocrew stop/, "no shell command");
}

test("this home's idle older lock holder is replaced without a dialog, by the port stop alone", async () => {
  const state = olderHomeGateway();
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "spawn");
  assert.strictEqual(state.dialogs.length, 0, "nothing would be lost, so nobody is asked");
  assert.deepStrictEqual(state.stops(), ["port-stop"]);
  assert.ok(state.statuses.some((text) => text.includes("0.14.0")), "the loading screen names the new version");
});

test("an idle macOS orphan that holds this home's lock is replaced by the port stop alone", async () => {
  // The harness has no postShutdown: a stop sent through /api/shutdown would
  // skip the CLI's refusals, so this replacement never sends one.
  const state = olderHomeGateway({ orphan: true });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "spawn");
  assert.strictEqual(state.dialogs.length, 0);
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "port-stop"]);
});

test("the commit is asked before the stop, so no turn starts in between", async () => {
  const state = olderHomeGateway();
  await state.decision.resolveGatewayConflict();
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "port-stop"]);
});

// `idle` leaves out a claimed cron run (one waiting out its jitter) and an
// unfinished cron fire, so no cron run may be cut by a stop nobody clicked.

test("a commit answer that counts no cron claims is replaced with no dialog", async () => {
  const state = olderHomeGateway({ idle: { commit: { state: "idle", cronClaims: 0 } } });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "spawn");
  assert.strictEqual(state.dialogs.length, 0);
  assert.deepStrictEqual(state.stops(), ["port-stop"]);
});

test("a commit answer that counts cron claims is running work: one dialog, no stop without the click", async () => {
  const state = olderHomeGateway({ idle: { commit: { state: "idle", cronClaims: 2 } }, respond: () => 1 });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assertOneTwoButtonDialog(state.dialogs);
  assert.match(state.dialogs[0].detail, /2 background jobs/);
  assert.deepStrictEqual(state.stops(), []);
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain", "idle:commit", "idle:release"], "Keep releases the hold");
});

test("an idle commit answer with no cron count (every released gateway) is asked about, never stopped without the click", async () => {
  const state = olderHomeGateway({ idle: { commit: { state: "idle" } }, respond: () => 1 });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assertOneTwoButtonDialog(state.dialogs);
  // The gateway said it runs no chats; only its cron runs are unknown.
  assert.match(state.dialogs[0].detail, /No chats are running\. Scheduled jobs could not be checked\./);
  assert.doesNotMatch(state.dialogs[0].detail, /could not tell/);
  assert.deepStrictEqual(state.stops(), []);
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain", "idle:commit", "idle:release"], "Keep releases the hold");
});

test("a click on stop after an idle answer with no cron count stops the gateway with no deadline", async () => {
  const state = olderHomeGateway({
    idle: { commit: { state: "idle" } }, respond: (options) => options.defaultId, stallAfter: "dialog",
  });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "spawn");
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "dialog", "port-stop"]);
});

test("a gateway that cannot commit after an idle answer is asked about, never stopped without the click", async () => {
  const state = olderHomeGateway({ idle: { commit: { state: "unsupported" } }, respond: () => 1 });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assertOneTwoButtonDialog(state.dialogs);
  assert.deepStrictEqual(state.stops(), []);
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain", "idle:commit"], "nothing was held, so nothing is released");
});

test("a commit that finds work asks like a plain one, and holds nothing to release", async () => {
  const state = olderHomeGateway({ idle: { commit: BUSY }, respond: () => 1 });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assertOneTwoButtonDialog(state.dialogs);
  assert.deepStrictEqual(state.stops(), []);
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain", "idle:commit"]);
});

test("a commit whose answer never arrived is asked about, and released when the old gateway is kept", async () => {
  const state = olderHomeGateway({ idle: { commit: { state: "down" } }, respond: () => 1 });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assertOneTwoButtonDialog(state.dialogs);
  assert.match(state.dialogs[0].detail, /could not tell/, "no answer: nothing is known");
  assert.deepStrictEqual(state.stops(), []);
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "dialog", "idle:release"],
    "the gateway may have taken the hold, so it is told to take turns again");
});

test("running work is the one thing the app asks about; Keep adopts the old gateway", async () => {
  const state = olderHomeGateway({ idle: { plain: BUSY }, respond: () => 1 });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assertOneTwoButtonDialog(state.dialogs);
  assert.match(state.dialogs[0].detail, /\b2\b/, "the chat count");
  assert.match(state.dialogs[0].detail, /\b1\b/, "the background count");
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain"], "a busy gateway is not asked to commit");
  assert.deepStrictEqual(state.stops(), [], "Keep stops nothing");
  assert.deepStrictEqual(state.ownership, ["reused-local"]);
});

test("background work alone (a workflow or cron run, no chat) is asked about, never stopped without the click", async () => {
  // The gateway counts running workflows and cron runs as background work.
  const state = olderHomeGateway({ idle: { plain: { state: "busy", turns: 0, background: 1 } }, respond: () => 1 });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assertOneTwoButtonDialog(state.dialogs);
  assert.match(state.dialogs[0].detail, /\b1\b/, "the background count");
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain"], "a busy gateway is not asked to commit");
  assert.deepStrictEqual(state.stops(), []);
});

test("a count of zero is left out of the busy detail", async () => {
  const state = olderHomeGateway({ idle: { plain: { state: "busy", turns: 3, background: 0 } }, respond: () => 1 });
  await state.decision.resolveGatewayConflict();
  assert.match(state.dialogs[0].detail, /\b3\b/);
  assert.doesNotMatch(state.dialogs[0].detail, /\b0\b/);
});

test("the default button stops the busy gateway and starts this version's", async () => {
  for (const orphan of [false, true]) {
    const state = olderHomeGateway({ orphan, idle: { plain: BUSY }, respond: (options) => options.defaultId });
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "spawn", String(orphan));
    assert.deepStrictEqual(state.events, ["idle:plain", "dialog", "port-stop"],
      `the stop waits for the click and is the port stop (orphan: ${orphan})`);
  }
});

test("a gateway that cannot say whether work is running is asked about, never stopped blind", async () => {
  for (const plain of [{ state: "unsupported" }, { state: "down" }, { state: "busy", turns: 0, background: 0 }]) {
    const state = olderHomeGateway({ idle: { plain }, respond: () => 1 });
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse", JSON.stringify(plain));
    assertOneTwoButtonDialog(state.dialogs);
    assert.deepStrictEqual(state.stops(), [], JSON.stringify(plain));
  }
});

test("Escape keeps the old gateway and stops nothing", async () => {
  const state = olderHomeGateway({ idle: { plain: BUSY }, respond: (options) => options.cancelId });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.deepStrictEqual(state.stops(), []);
});

test("a holder that changes between the commit and the stop gets no release", async () => {
  const state = olderHomeGateway({ replaceAfter: "idle:commit" });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.deepStrictEqual(state.stops(), []);
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain", "idle:commit"]);
});

test("a failed stop after a commit releases the old gateway and fails the start", async () => {
  const state = olderHomeGateway({ portStopWorks: false });
  assert.deepStrictEqual(await state.decision.resolveGatewayConflict(), { stopFailed: [OLD_PID] });
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "port-stop", "idle:release"]);
});

test("a stop refused because another gateway took the port goes back through the decision", async () => {
  const state = olderHomeGateway({ takenDuringStop: true });
  // The new holder is the app's own version, so the decision reuses it.
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.deepStrictEqual(state.stopPids, [OLD_PID], "the stop names the pid the app checked");
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "port-stop"], "no release reaches the new holder");
});

test("a launch that already rechecked the holder fails the start when the port changes hands during the stop", async () => {
  const state = olderHomeGateway({ takenDuringStop: true });
  // Depth 1: the decision does not run again, so the new holder is not reused,
  // and the failure names the pid that now holds the port.
  assert.deepStrictEqual(await state.decision.resolveGatewayConflict(1), { stopFailed: [NEW_PID] });
  assert.deepStrictEqual(state.ownership, [], "no gateway is adopted");
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "port-stop"]);
});

test("a commit with no answer, a click on stop, then a failed stop: the old gateway is released", async () => {
  const state = olderHomeGateway({ idle: { commit: { state: "down" } }, respond: () => 0, portStopWorks: false });
  assert.deepStrictEqual(await state.decision.resolveGatewayConflict(), { stopFailed: [OLD_PID] });
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "dialog", "port-stop", "idle:release"]);
});

test("Keep lasts while the app runs; a new launch asks again", async () => {
  const state = olderHomeGateway({ idle: { plain: BUSY }, respond: () => 1 });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(state.dialogs.length, 1, "the same session does not ask twice");
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain"]);
  assert.strictEqual(await state.makeDecision().resolveGatewayConflict(), "reuse");
  assert.strictEqual(state.dialogs.length, 2, "a new launch asks again");
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain", "idle:plain"]);
});

// A gateway that reports a worktree removal or a cutover in progress
// (`held_off`) must not be stopped: a stop would cut that work, and
// `kirocrew stop` refuses it anyway. The old gateway is kept, with no dialog.

const HELD_OFF = "removal_in_progress";

test("a plain answer that is held off stops nothing, asks nobody and sends no commit", async () => {
  for (const orphan of [false, true]) {
    for (const plain of [{ state: "idle", heldOff: HELD_OFF }, { ...BUSY, heldOff: HELD_OFF }]) {
      const label = JSON.stringify({ orphan, plain });
      const state = olderHomeGateway({ orphan, idle: { plain } });
      assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse", label);
      assert.deepStrictEqual(state.events, ["idle:plain"], label);
      assert.strictEqual(state.dialogs.length, 0, label);
      assert.deepStrictEqual(state.stops(), [], label);
      assert.deepStrictEqual(state.ownership, ["reused-local"], label);
    }
  }
});

test("a commit answer that is held off stops nothing, asks nobody and releases the hold once", async () => {
  for (const orphan of [false, true]) {
    const state = olderHomeGateway({ orphan, idle: { commit: { state: "idle", heldOff: HELD_OFF } } });
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse", String(orphan));
    assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit", "idle:release"], String(orphan));
    assert.strictEqual(state.dialogs.length, 0, String(orphan));
    assert.deepStrictEqual(state.stops(), [], String(orphan));
    assert.deepStrictEqual(state.ownership, ["reused-local"], String(orphan));
  }
});

test("a busy commit answer that is held off stops nothing and asks nobody; it held nothing to release", async () => {
  const state = olderHomeGateway({ orphan: true, idle: { commit: { ...BUSY, heldOff: HELD_OFF } } });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.deepStrictEqual(state.events, ["idle:plain", "idle:commit"]);
  assert.strictEqual(state.dialogs.length, 0);
});

test("a held-off gateway is kept while the app runs; a new launch asks again", async () => {
  const state = olderHomeGateway({ idle: { plain: { state: "idle", heldOff: HELD_OFF } } });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain"], "the same session does not ask again");
  assert.strictEqual(await state.makeDecision().resolveGatewayConflict(), "reuse");
  assert.deepStrictEqual(state.idleAsks(), ["idle:plain", "idle:plain"], "a new launch asks again");
  assert.strictEqual(state.dialogs.length, 0);
  assert.deepStrictEqual(state.stops(), []);
});

// The gateway takes new turns again two minutes after its committed answer, so
// that answer is good for a stop with no dialog only for a while.

test("an idle answer the app was too slow to act on stops nothing: the gateway is released and asked again", async () => {
  const state = olderHomeGateway({ stallAfter: "idle:commit" });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "spawn");
  assert.deepStrictEqual(state.events,
    ["idle:plain", "idle:commit", "idle:release", "idle:plain", "idle:commit", "port-stop"],
    "the stop rests on the second answer, which is fresh");
  assert.strictEqual(state.dialogs.length, 0);
});

test("the time for a stop with no dialog is counted from before the commit is sent", async () => {
  const inTime = olderHomeGateway({ stallAfter: "idle:plain" });
  await inTime.decision.resolveGatewayConflict();
  assert.deepStrictEqual(inTime.events, ["idle:plain", "idle:commit", "port-stop"], "a stall before the commit costs nothing");
  const slowCommit = olderHomeGateway({ stallAfter: "idle:commit", stallMs: 79_000 });
  await slowCommit.decision.resolveGatewayConflict();
  assert.deepStrictEqual(slowCommit.stops(), ["port-stop"], "79 seconds after the commit was sent is in time");
  const tooSlow = olderHomeGateway({ stallAfter: "idle:commit", stallMs: 80_001 });
  await tooSlow.decision.resolveGatewayConflict();
  assert.deepStrictEqual(tooSlow.idleAsks().slice(0, 3), ["idle:plain", "idle:commit", "idle:release"],
    "past 80 seconds the answer is spent");
});

test("a launch that is too slow a second time asks the person instead of going round again", async () => {
  const kept = olderHomeGateway({ stallAfter: "idle:commit", stalls: 2, respond: () => 1 });
  assert.strictEqual(await kept.decision.resolveGatewayConflict(), "reuse");
  assert.deepStrictEqual(kept.events, [
    "idle:plain", "idle:commit", "idle:release",
    "idle:plain", "idle:commit", "idle:release", "dialog",
  ], "two tries, each released, then the question; Keep sends no second release");
  assertOneTwoButtonDialog(kept.dialogs);
  assert.deepStrictEqual(kept.stops(), []);
  const stopped = olderHomeGateway({ stallAfter: "idle:commit", stalls: 2, respond: () => 0 });
  assert.strictEqual(await stopped.decision.resolveGatewayConflict(), "spawn");
  assert.deepStrictEqual(stopped.events.slice(-2), ["dialog", "port-stop"], "the click is what the stop rests on");
  const failed = olderHomeGateway({ stallAfter: "idle:commit", stalls: 2, respond: () => 0, portStopWorks: false });
  assert.deepStrictEqual(await failed.decision.resolveGatewayConflict(), { stopFailed: [OLD_PID] });
  assert.strictEqual(failed.idleAsks().filter((ask) => ask === "idle:release").length, 2,
    "each try was released once; the failed stop sends no third release");
});

test("a release that found nothing held, or was not confirmed, is logged; a confirmed one is not", async () => {
  const keepAfterLostCommit = (release) => olderHomeGateway({
    idle: { commit: { state: "down" }, release }, respond: () => 1,
  });
  for (const release of [{ state: "released", released: false }, { state: "down" }, { state: "unsupported" }]) {
    const state = keepAfterLostCommit(release);
    await state.decision.resolveGatewayConflict();
    assert.strictEqual(state.releaseLogs().length, 1, JSON.stringify(release));
  }
  const confirmed = keepAfterLostCommit({ state: "released", released: true });
  await confirmed.decision.resolveGatewayConflict();
  assert.deepStrictEqual(confirmed.releaseLogs(), []);
});

test("a stop the person clicked has no deadline", async () => {
  for (const idle of [{ plain: BUSY }, { commit: { state: "down" } }]) {
    const state = olderHomeGateway({ idle, respond: () => 0, stallAfter: "dialog" });
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "spawn", JSON.stringify(idle));
    assert.deepStrictEqual(state.stops(), ["port-stop"], JSON.stringify(idle));
    assert.ok(!state.idleAsks().includes("idle:release"), JSON.stringify(idle));
  }
});

test("a failed stop with no commit sends no release", async () => {
  const state = olderHomeGateway({
    idle: { plain: BUSY }, respond: () => 0, portStopWorks: false,
  });
  assert.deepStrictEqual(await state.decision.resolveGatewayConflict(), { stopFailed: [OLD_PID] });
  assert.ok(!state.idleAsks().includes("idle:release"));
});

// Gateways the app may NOT stop, or has no reason to replace. One from this
// app's bundle keeps the stale warning it always had (askAboutExistingGateway),
// which never asks the gateway whether it is idle; Continue stops nothing.

// The stale warning's own button that keeps the gateway.
const CONTINUE = "Continue with existing gateway";
const answerContinue = (options) => options.buttons.indexOf(CONTINUE);

test("an older gateway a service manager runs gets the stale warning and no idle ask", async () => {
  const state = olderHomeGateway({ owner: "service", command: BUNDLE_GATEWAY_COMMAND, respond: answerContinue });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(state.dialogs.length, 1);
  assert.ok(state.dialogs[0].buttons.includes(CONTINUE));
  assert.deepStrictEqual(state.events, ["dialog"]);
  assert.deepStrictEqual(state.ownership, ["reused-service"]);
});

test("an orphan whose owner reads as a service gets the stale warning and no idle ask", async () => {
  const state = olderHomeGateway({
    owner: "service", orphan: true, command: BUNDLE_GATEWAY_COMMAND, respond: answerContinue,
  });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(state.dialogs.length, 1);
  assert.deepStrictEqual(state.events, ["dialog"]);
});

test("an older orphan from this app's bundle that does not hold this home's lock gets the stale warning only", async () => {
  const state = olderHomeGateway({ orphan: true, lockHolder: 0, command: BUNDLE_GATEWAY_COMMAND, respond: answerContinue });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(state.dialogs.length, 1);
  assert.ok(state.dialogs[0].buttons.includes(CONTINUE));
  assert.deepStrictEqual(state.idleAsks(), []);
  assert.deepStrictEqual(state.stops(), []);
});

test("an older gateway with no proof the app may stop it is never asked whether it is idle", async () => {
  // Only a gateway from this app's bundle was ever warned about.
  for (const [command, warned] of [[BUNDLE_GATEWAY_COMMAND, 1], [OLD_GATEWAY_COMMAND, 0]]) {
    const state = olderHomeGateway({ lockHolder: 0, command, respond: answerContinue });
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse", command);
    assert.strictEqual(state.dialogs.length, warned, command);
    assert.deepStrictEqual(state.idleAsks(), [], command);
    assert.deepStrictEqual(state.stops(), [], command);
  }
});

test("a held-off gateway from this app's bundle gets the stale warning; one from elsewhere is kept quietly", async () => {
  for (const [command, warned] of [[BUNDLE_GATEWAY_COMMAND, 1], [OLD_GATEWAY_COMMAND, 0]]) {
    const state = olderHomeGateway({
      command, respond: answerContinue, idle: { plain: { state: "idle", heldOff: "cutover_in_progress" } },
    });
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse", command);
    assert.strictEqual(state.dialogs.length, warned, command);
    if (warned) assert.ok(state.dialogs[0].buttons.includes(CONTINUE), command);
    assert.deepStrictEqual(state.stops(), [], command);
  }
});

test("an older gateway that is not local is never asked or stopped", async () => {
  // A remote crew configured on this port is a tunnel, and a foreign owner is
  // a process the app cannot attribute; neither is this computer's gateway.
  for (const options of [{ remoteHost: "devbox.example" }, { owner: "foreign" }]) {
    const state = olderHomeGateway(options);
    await state.decision.resolveGatewayConflict();
    const label = JSON.stringify(options);
    assert.strictEqual(state.dialogs.length, 0, label);
    assert.deepStrictEqual(state.idleAsks(), [], label);
    assert.deepStrictEqual(state.stops(), [], label);
  }
});

test("an older gateway a supervisor may start again is never asked or stopped", async () => {
  // In its parent's process group: a runit-style supervisor (no terminal) or a
  // script loop in a terminal tab, under nohup or in tmux (a terminal); and a
  // group that cannot be read counts the same.
  for (const group of ["900 0", "900 -1", "900 900", ""]) {
    const state = olderHomeGateway({ group });
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse", JSON.stringify(group));
    assert.strictEqual(state.dialogs.length, 0, JSON.stringify(group));
    assert.deepStrictEqual(state.events, [], JSON.stringify(group));
  }
});

test("a supervised older gateway from this app's bundle gets the stale warning, never an idle ask or a stop", async () => {
  const state = olderHomeGateway({ group: "900 0", command: BUNDLE_GATEWAY_COMMAND, respond: answerContinue });
  assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse");
  assert.strictEqual(state.dialogs.length, 1);
  assert.deepStrictEqual(state.dialogs[0].buttons, [CONTINUE, "Quit"], "no stop is offered: it is no orphan");
  assert.deepStrictEqual(state.idleAsks(), []);
  assert.deepStrictEqual(state.stops(), []);
});

test("a gateway in a group of its own, with or without a terminal, or an orphan, is not taken for a supervised one", async () => {
  for (const options of [{ group: `${OLD_PID} 0` }, { group: `${OLD_PID} 4300` }, { group: "900 0", orphan: true }]) {
    const state = olderHomeGateway(options);
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "spawn", JSON.stringify(options));
    assert.deepStrictEqual(state.stops(), ["port-stop"], JSON.stringify(options));
  }
});

test("a gateway of the app's own version, or a newer one, is reused as it is", async () => {
  for (const gatewayVersion of ["0.14.0", "0.15.0"]) {
    const state = olderHomeGateway({ gatewayVersion });
    assert.strictEqual(await state.decision.resolveGatewayConflict(), "reuse", gatewayVersion);
    assert.strictEqual(state.dialogs.length, 0);
    assert.deepStrictEqual(state.events, []);
  }
});
