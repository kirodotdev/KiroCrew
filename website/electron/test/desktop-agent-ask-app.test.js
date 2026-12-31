"use strict";

// The Ask app's ways into the desktop agent's owner: `ask()`, which the
// deep-link handler calls for `kirocrew://ask`, `askAppQuit()`, which it calls
// for the Ask app's Quit (`kirocrew://ask/quit`), and Settings' Open
// (`desktop-agent:open-ask-app`), which starts the Ask app nested in this one
// (runtime/desktop-agent/ask-app.js). An ask shows the panel as the tray's Ask
// does, except that the panel hears a summon, never the shortcut, so a click
// is never a listen, a send or a stop (DesktopAgentPage.summon.test.tsx). The
// Ask app's Quit ends the panel's listening as a hidden window does
// (DesktopAgentPage.handsFree.test.tsx), and the panel keeps its own Stop and
// hide.

const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { BOUNDED, FRONT_APP, harness } = require("./desktop-agent-test-helpers");
const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { STOP_PATH } = require("../runtime/desktop-agent/run-stop");
const { findAskApp, createAskAppOpener } = require("../runtime/desktop-agent/ask-app");
const { readFrontApp, sameFrontApp } = require("../runtime/desktop-agent/front-app");

const GET = "desktop-agent:get-config";
const SET = "desktop-agent:set-config";
const OPEN = "desktop-agent:open-ask-app";

async function turnedOn(options) {
  const h = harness(options);
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY }), { ok: true, error: "" });
  return h;
}

/** What the panel's document heard, that it shows left out (its own test below). */
const sentChannels = (wc) => wc.sent.map(([channel]) => channel).filter((channel) => channel !== "desktop-agent:panel-shown");
const focused = (win) => win.calls.filter(([name]) => name === "focus").length;

/** The panel shown, loaded and reporting a run, as an ask during a run finds it. */
async function liveRun(h) {
  assert.equal(h.agent.ask(), true);
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  assert.equal(await h.invoke("desktop-agent:state", win.webContents, { live: true }), true);
  return win;
}

test("an ask shows the panel with the keys and the panel hears a summon, never the shortcut", BOUNDED, async () => {
  const h = await turnedOn();
  assert.equal(h.agent.ask({ front: Promise.resolve(FRONT_APP) }), true);
  const win = h.panel();
  assert.equal(win.visible, true);
  await h.agent.whenAskSettled();
  assert.equal(focused(win), 1, "the app in front is the one the link came from: the person can type at once");
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  assert.deepEqual(sentChannels(win.webContents), ["desktop-agent:summon"]);
  assert.deepEqual(h.gateway.seen(), [], "an ask asks the gateway for nothing");
});

test("an ask that makes the panel leaves the activation policy alone and still gives the keys", BOUNDED, async () => {
  // Making the panel's window never changes the process type, so the app the
  // check reads is still the one the link came from.
  const h = await turnedOn({ frontApp: async () => FRONT_APP });
  assert.equal(h.agent.ask({ front: Promise.resolve(FRONT_APP) }), true);
  await h.agent.whenAskSettled();
  assert.equal(focused(h.panel()), 1);
  assert.equal(h.made.length, 1, "the check's show makes no second window");
  assert.deepEqual(h.dock, []);
});

test("an ask whose front app changed before the panel shows leaves the keys with that app", BOUNDED, async () => {
  // A cold launch shows the panel seconds after the click; by then the person
  // may be typing in another app.
  for (const [frontNow, atArrival] of [
    ["ASN:0x0-0x9:", FRONT_APP],
    [FRONT_APP, null],
    [null, FRONT_APP],
    [FRONT_APP, () => Promise.reject(new Error("unread"))],
  ]) {
    const h = await turnedOn({ frontApp: async () => frontNow });
    assert.equal(h.agent.ask({ front: typeof atArrival === "function" ? atArrival() : atArrival }), true);
    const win = h.panel();
    assert.equal(win.visible, true, "the panel still shows, and a click gives it the keys");
    await h.agent.whenAskSettled();
    assert.equal(focused(win), 0, String(frontNow));
    await win.webContents.loaded;
    win.webContents.emit("did-finish-load");
    assert.deepEqual(sentChannels(win.webContents), ["desktop-agent:summon"]);
  }
  const bare = await turnedOn();
  bare.agent.ask();
  await bare.agent.whenAskSettled();
  assert.equal(focused(bare.panel()), 0, "an ask with no front app read takes no keys");
});

test("a shortcut press takes the keys at once and reads no front app", BOUNDED, async () => {
  const h = await turnedOn({ frontApp: async () => "ASN:0x0-0x9:" });
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  assert.equal(focused(h.panel()), 1);
  assert.equal(h.frontReads(), 0);
});

/** A front app read the test answers when it chooses. */
function heldRead() {
  let answer;
  const promise = new Promise((resolve) => { answer = resolve; });
  return { promise, answer };
}

/** The panel's document loaded, as its reports and its Escape need. */
async function loaded(win) {
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  return win;
}

test("an ask's late check keeps a panel the person hid with Escape hidden", BOUNDED, async () => {
  const now = heldRead();
  const h = await turnedOn({ frontApp: () => now.promise });
  assert.equal(h.agent.ask({ front: Promise.resolve(FRONT_APP) }), true);
  const win = await loaded(h.panel());
  await h.send("desktop-agent:hide", win.webContents);
  assert.equal(win.visible, false);
  now.answer(FRONT_APP);
  await h.agent.whenAskSettled();
  assert.equal(win.visible, false, "the check found the same app in front, but the panel was dismissed");
  assert.equal(focused(win), 0);
});

test("only the latest ask's check gives the keys: an earlier one that answers late gives none", BOUNDED, async () => {
  const reads = [heldRead(), heldRead()];
  let next = 0;
  const h = await turnedOn({ frontApp: () => reads[next++].promise });
  assert.equal(h.agent.ask({ front: Promise.resolve(FRONT_APP) }), true);
  const first = h.agent.whenAskSettled();
  assert.equal(h.agent.ask({ front: Promise.resolve("ASN:0x0-0x9:") }), true);
  const win = h.panel();
  reads[0].answer(FRONT_APP);
  reads[1].answer(FRONT_APP);
  await first;
  await h.agent.whenAskSettled();
  assert.equal(focused(win), 0, "the first ask's app is still in front, but the latest ask came from another app");
  assert.equal(win.visible, true);

  // An ask during a run is the latest too, though it only shows the panel.
  const held = heldRead();
  const during = await turnedOn({ frontApp: () => held.promise });
  assert.equal(during.agent.ask({ front: Promise.resolve(FRONT_APP) }), true);
  const early = during.agent.whenAskSettled();
  const shown = await loaded(during.panel());
  assert.equal(await during.invoke("desktop-agent:state", shown.webContents, { live: true }), true);
  assert.equal(during.agent.ask({ front: Promise.resolve(FRONT_APP) }), true);
  assert.equal(await during.invoke("desktop-agent:state", shown.webContents, { live: false }), true);
  held.answer(FRONT_APP);
  await early;
  assert.equal(focused(shown), 0, "the run ended before the first check answered, and a later ask came since");
});

test("an ask's check gives no keys while the panel is listening, and a new panel is not listening", BOUNDED, async () => {
  const now = heldRead();
  const h = await turnedOn({ frontApp: () => now.promise });
  assert.equal(h.agent.ask({ front: Promise.resolve(FRONT_APP) }), true);
  const win = await loaded(h.panel());
  assert.equal(await h.invoke("desktop-agent:state", win.webContents, { live: false, listening: true }), true);
  now.answer(FRONT_APP);
  await h.agent.whenAskSettled();
  assert.equal(focused(win), 0, "dictation leaves the keys with the app the person speaks into");
  assert.equal(win.visible, true);

  win.destroy();
  assert.equal(h.agent.ask({ front: Promise.resolve(FRONT_APP) }), true);
  const fresh = h.panel();
  assert.notEqual(fresh, win);
  await h.agent.whenAskSettled();
  assert.equal(focused(fresh), 1, "the listening document went away with its window");
});

test("an ask during a run only shows the panel: no summon, no stop, the keys stay put", BOUNDED, async () => {
  const h = await turnedOn();
  const win = await liveRun(h);
  await h.send("desktop-agent:hide", win.webContents);
  const before = focused(win);
  assert.equal(h.agent.ask(), true);
  assert.equal(win.visible, true);
  assert.equal(focused(win), before);
  assert.deepEqual(
    sentChannels(win.webContents), ["desktop-agent:summon", "desktop-agent:panel-hidden"],
    "the first ask's summon and the hide, and no summon for this ask",
  );
  assert.deepEqual(h.gateway.seen(), []);
});

test("an ask the panel may not answer is false and opens nothing", BOUNDED, async () => {
  const off = harness();
  await off.agent.refresh();
  assert.equal(off.agent.ask(), false, "the agent is off");
  assert.equal(off.made.length, 0);

  const elsewhere = await turnedOn();
  elsewhere.state.ownership = "none";
  await elsewhere.agent.refresh();
  assert.equal(elsewhere.agent.ask(), false, "another app runs the gateway");
  assert.equal(elsewhere.made.length, 0);

  const gone = await turnedOn();
  gone.agent.dispose();
  assert.equal(gone.agent.ask(), false, "after quit");
  assert.equal(gone.made.length, 0);
});

const HIDDEN = "desktop-agent:panel-hidden";
const hiddenNotices = (wc) => sentChannels(wc).filter((channel) => channel === HIDDEN).length;

test("the Ask app's Quit ends the panel's listening and nothing else: the panel stays and the gateway hears nothing", BOUNDED, async () => {
  const h = await turnedOn();
  assert.equal(h.agent.ask(), true);
  const win = h.panel();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  assert.equal(await h.invoke("desktop-agent:state", win.webContents, { live: false, listening: true }), true);
  assert.equal(hiddenNotices(win.webContents), 0);
  h.agent.askAppQuit();
  assert.equal(hiddenNotices(win.webContents), 1, "its document ends its listening, as a hidden window tells it to");
  assert.equal(win.visible, true, "the panel keeps its own hide");
  assert.deepEqual(h.gateway.seen(), [], "no stop and no request");
});

test("the Ask app's Quit during a run ends the listening only: the run goes on with its Stop", BOUNDED, async () => {
  const h = await turnedOn();
  const win = await liveRun(h);
  assert.equal(await h.invoke("desktop-agent:state", win.webContents, { live: true, listening: true }), true);
  h.agent.askAppQuit();
  assert.equal(hiddenNotices(win.webContents), 1);
  assert.equal(win.visible, true);
  assert.deepEqual(h.gateway.seen(), [], "no stop reaches the gateway");
  assert.ok(h.agent.trayItems().some((item) => item.label === "Stop"), "Stop stays in the tray");
});

test("the Ask app's Quit drops a press still waiting for the panel's document", BOUNDED, async () => {
  const h = await turnedOn();
  h.globalShortcut.registered.get(SUGGESTED_HOTKEY)();
  const win = h.panel();
  h.agent.askAppQuit();
  await win.webContents.loaded;
  win.webContents.emit("did-finish-load");
  assert.deepEqual(sentChannels(win.webContents), [HIDDEN], "the load hears no shortcut");
});

test("the Ask app's Quit ends listening whether or not the agent is usable, and does nothing after quit", BOUNDED, async () => {
  const h = await turnedOn();
  const win = await liveRun(h);
  await h.invoke(SET, h.dashboard(), { enabled: false });
  assert.equal(win.visible, true, "a live run keeps the panel with the agent off");
  h.agent.askAppQuit();
  assert.equal(hiddenNotices(win.webContents), 1, "with the agent off");

  const none = harness();
  await none.agent.refresh();
  none.agent.askAppQuit();
  assert.equal(none.made.length, 0, "no panel is made for it");

  h.agent.dispose();
  const before = win.webContents.sent.length;
  h.agent.askAppQuit();
  assert.equal(win.webContents.sent.length, before, "after quit");
});

function opener(answers) {
  const calls = [];
  return {
    calls,
    openAskApp: async () => {
      calls.push("open");
      return answers.shift();
    },
  };
}

test("Settings' Open starts the Ask app while the panel could show, and answers whether it did", BOUNDED, async () => {
  const fake = opener([true, false, "yes"]);
  const h = await turnedOn({ openAskApp: fake.openAskApp });
  const settings = h.dashboard();
  assert.equal(await h.invoke(OPEN, settings, "/Applications/Other.app"), true);
  assert.equal(await h.invoke(OPEN, settings), false, "a failed open answers false");
  assert.equal(await h.invoke(OPEN, settings), false, "only a true answer is an open");
  assert.deepEqual(fake.calls, ["open", "open", "open"]);
  assert.ok(h.gated.includes(OPEN), "every call goes through the local-dashboard gate");
});

test("the config says whether this build holds the Ask app, read each time", BOUNDED, async () => {
  let held = true;
  const h = harness({ hasAskApp: () => held });
  assert.equal((await h.invoke(GET, h.dashboard())).askApp, true);
  held = false;
  assert.equal((await h.invoke(GET, h.dashboard())).askApp, false);
});

test("Settings' Open is refused off the dashboard, while the agent is off and while it is not offered", BOUNDED, async () => {
  const fake = opener([true, true, true]);
  const h = harness({ openAskApp: fake.openAskApp });
  assert.equal(await h.invoke(OPEN, h.dashboard()), false, "the agent is off");
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY }), { ok: true, error: "" });
  assert.equal(await h.invoke(OPEN, h.dashboard({ admit: false })), false, "a document the gate refuses");
  const sub = h.dashboard();
  assert.equal(await h.handlers.get(OPEN)(h.eventFor(sub, { senderFrame: {} })), false, "a subframe");
  h.state.ownership = "none";
  assert.equal(await h.invoke(OPEN, h.dashboard()), false, "another app runs the gateway");
  assert.deepEqual(fake.calls, [], "the Ask app was never started");
});

const BUNDLE = "/Applications/Kiro Crew QA.app";
const NESTED = `${BUNDLE}/Contents/Applications`;
const enoent = () => {
  throw Object.assign(new Error("ENOENT: no such file or directory"), { code: "ENOENT" });
};

/** A directory listing of *names* for NESTED alone; *names* may be a function that throws. */
function listing(names) {
  const dirs = [];
  return {
    dirs,
    readdir: (dir) => {
      dirs.push(dir);
      assert.equal(dir, NESTED);
      return typeof names === "function" ? names() : names;
    },
  };
}

test("the Ask app is the one .app in its bundle's Contents/Applications, whatever packaging named it", () => {
  // Staging names it after the pack's display name (`-c.mac.extendInfo.CFBundleDisplayName`),
  // which app.getName() need not match; both signing lanes take every .app there.
  for (const names of [["Ask Kiro Crew QA.app"], [".DS_Store", "Ask Kiro Crew QA.app", "notes.txt"]]) {
    assert.deepEqual(findAskApp(BUNDLE, listing(names).readdir), {
      path: `${NESTED}/Ask Kiro Crew QA.app`,
      refusal: "",
    });
  }
  for (const [names, refusal] of [
    [[], "the Ask app is not in this app's bundle"],
    [[".DS_Store", "Ask.txt"], "the Ask app is not in this app's bundle"],
    [enoent, "the Ask app is not in this app's bundle"],
    [["Ask Kiro Crew.app", "Ask Kiro Crew QA.app"], "this app's bundle holds 2 apps in Contents/Applications"],
  ]) {
    assert.deepEqual(findAskApp(BUNDLE, listing(names).readdir), { path: "", refusal }, String(names));
  }
  assert.throws(
    () => findAskApp(BUNDLE, listing(() => { throw Object.assign(new Error("EACCES"), { code: "EACCES" }); }).readdir),
    { message: "EACCES" },
    "a folder that cannot be listed is a failure, not a missing app",
  );
});

test("the Ask app is looked for only in an absolute .app bundle", () => {
  for (const bundle of ["", "relative/Kiro Crew.app", "/opt/kiro-crew", "/Applications/Kiro Crew.app/", null, undefined]) {
    const { dirs, readdir } = listing(["Ask Kiro Crew.app"]);
    assert.deepEqual(findAskApp(bundle, readdir), { path: "", refusal: "no Ask app path for this app" }, String(bundle));
    assert.deepEqual(dirs, [], "nothing is listed");
  }
});

test("the opener opens only an Ask app that is there, and never rejects", BOUNDED, async () => {
  const TARGET = `${NESTED}/Ask Kiro Crew QA.app`;
  function make({ bundle = BUNDLE, names = ["Ask Kiro Crew QA.app"], openPath = async () => "" } = {}) {
    const lines = [];
    const opened = [];
    const { open, present } = createAskAppOpener({
      appBundle: typeof bundle === "function" ? bundle : () => bundle,
      readdir: listing(names).readdir,
      openPath: async (target) => {
        opened.push(target);
        return openPath(target);
      },
      log: (line) => lines.push(line),
    });
    return { open, present, lines, opened };
  }

  const ok = make();
  assert.equal(ok.present(), true);
  assert.equal(await ok.open(), true);
  assert.deepEqual(ok.opened, [TARGET]);
  assert.deepEqual(ok.lines, []);

  for (const [options, line] of [
    [{ bundle: "" }, "desktop agent: no Ask app path for this app"],
    [{ names: enoent }, "desktop agent: the Ask app is not in this app's bundle"],
    [{ names: [] }, "desktop agent: the Ask app is not in this app's bundle"],
    [{ names: ["Ask A.app", "Ask B.app"] }, "desktop agent: this app's bundle holds 2 apps in Contents/Applications"],
    [{ names: () => { throw new Error("EACCES"); } }, "desktop agent: opening the Ask app failed: EACCES"],
    [{ openPath: async () => "Failed to open path" }, "desktop agent: opening the Ask app failed: Failed to open path"],
    [{ openPath: async () => { throw new Error("boom"); } }, "desktop agent: opening the Ask app failed: boom"],
    [{ bundle: () => { throw new Error("no bundle"); } }, "desktop agent: opening the Ask app failed: no bundle"],
  ]) {
    const refused = make(options);
    assert.equal(refused.present(), options.openPath !== undefined, "it is there only when just the open fails");
    assert.equal(await refused.open(), false, line);
    assert.deepEqual(refused.lines, [line]);
    if (!options.openPath) assert.deepEqual(refused.opened, [], line);
  }
});

test("the front app is lsappinfo's front ASN, and any other answer is none", BOUNDED, async () => {
  const calls = [];
  const execFile = (answer) => (file, args, options, done) => {
    calls.push([file, args, options.timeout > 0]);
    if (answer instanceof Error && answer.message === "sync") throw answer;
    if (answer instanceof Error) done(answer, "");
    else done(null, answer);
  };
  assert.equal(await readFrontApp({ platform: "darwin", execFile: execFile("ASN:0x0-0x2e02e:\n") }), "ASN:0x0-0x2e02e:");
  assert.deepEqual(calls, [["/usr/bin/lsappinfo", ["front"], true]]);
  for (const answer of ["", "\n", "[ NULL ] \n", new Error("exit 1"), new Error("sync")]) {
    assert.equal(await readFrontApp({ platform: "darwin", execFile: execFile(answer) }), null, String(answer));
  }
  calls.length = 0;
  assert.equal(await readFrontApp({ platform: "linux", execFile: execFile("ASN:0x0-0x1:") }), null);
  assert.deepEqual(calls, [], "read only on macOS");
});

test("the front app is the same only when both reads name one app", BOUNDED, async () => {
  assert.equal(await sameFrontApp(Promise.resolve("ASN:0x0-0x1:"), Promise.resolve("ASN:0x0-0x1:")), true);
  for (const [before, after] of [
    ["ASN:0x0-0x1:", "ASN:0x0-0x2:"],
    [null, null],
    ["", ""],
    [undefined, "ASN:0x0-0x1:"],
    ["ASN:0x0-0x1:", null],
    [() => Promise.reject(new Error("unread")), "ASN:0x0-0x1:"],
  ]) {
    assert.equal(await sameFrontApp(typeof before === "function" ? before() : before, after), false, String(before));
  }
});

// main.js cannot load outside Electron, so how it composes these is pinned in
// source; what the hidden window and the connect do with them is
// ask-launch-hidden-window.test.js's, and what a link does is
// deep-link-handler.test.js's.
const read = (file) => fs.readFileSync(path.join(__dirname, "..", file), "utf8");

test("main.js hands the Ask app's link to the agent and applies a held ask once the agent knows it is offered", () => {
  const main = read("main.js");
  const handler = main.indexOf("deepLinks = createDeepLinkHandler({");
  assert.ok(handler > 0);
  const handlerCall = main.slice(handler, main.indexOf("});", handler));
  assert.ok(handlerCall.includes("ask: (request) => desktopAgent?.ask(request) === true,"));
  assert.ok(handlerCall.includes("askAppQuit: () => desktopAgent?.askAppQuit(),"), "the Ask app's Quit reaches the agent");
  assert.ok(handlerCall.includes("frontApp: () => readFrontApp(),"), "the front app is read as each link arrives");
  const owner = main.indexOf("desktopAgent = initDesktopAgent({");
  const opener = main.indexOf("const askApp = createAskAppOpener({");
  assert.ok(opener > 0 && owner > opener, "the opener exists before the owner");
  const ownerCall = main.slice(owner, main.indexOf("\n  });", owner));
  assert.ok(ownerCall.includes("openAskApp: askApp.open,"), "the owner gets the Ask app's opener");
  assert.ok(ownerCall.includes("hasAskApp: askApp.present,"), "and whether this build holds one");
  assert.ok(ownerCall.includes("frontApp: () => readFrontApp(),"), "and reads the front app as an ask shows");
  const openerCall = main.slice(opener, main.indexOf("\n  });", opener));
  assert.ok(openerCall.includes("appBundle: () => appBundlePath(process.resourcesPath),"), "the shell's own bundle");
  assert.ok(openerCall.includes("readdir: (dir) => fs.readdirSync(dir),"), "listed on disk");
  assert.equal(openerCall.includes("getName"), false, "the Ask app is never looked up by a name");
  const launch = main.indexOf("const askLaunch = deepLinks?.askLaunch() === true;");
  assert.ok(launch > opener, "whether this is a launch for the Ask app is read once");
  const window = main.indexOf("const mainWindow = windows.createMainWindow({ show: !askLaunch, behind: openedBehind });", launch);
  assert.ok(window > launch, "an ask launch builds the window hidden");
  const connected = main.indexOf("await gateway.connect(mainWindow, BACKEND_URL, {\n    hidden: askLaunch || openedBehind,", window);
  assert.ok(connected > window, "and connects it without a reveal");
  const refreshed = main.indexOf("await desktopAgent.refresh();\n  deepLinks?.desktopAgentReady();", connected);
  assert.ok(refreshed > connected, "a held ask waits for the gateway and the agent's read");
  assert.equal(main.split("askLaunch()").length - 1, 1, "and never read again, so a later link cannot hide a shown window");
});

test("the panel's document hears each time it is in view again, after a summons that showed it, and never behind a lock", BOUNDED, async () => {
  const h = await turnedOn();
  const wc = (await liveRun(h)).webContents;
  const win = h.panel();
  assert.equal(await h.invoke("desktop-agent:state", wc, { live: false }), true);
  const settled = () => new Promise((resolve) => setImmediate(resolve));
  await settled();
  const heard = async (act) => {
    wc.sent.length = 0;
    act();
    await settled();
    return wc.sent.map(([channel]) => channel);
  };
  const [SUMMON, SHOWN] = ["desktop-agent:summon", "desktop-agent:panel-shown"];
  assert.deepEqual(await heard(() => win.hide()), [HIDDEN]);
  assert.deepEqual(await heard(() => h.agent.ask()), [SUMMON, SHOWN]);
  // macOS shows it, with no summons.
  win.hide();
  assert.deepEqual(await heard(() => win.showInactive()), [SHOWN]);
  // A lock covers a shown window; the unlock says it is in view.
  assert.deepEqual(await heard(() => h.powerMonitor.emit("lock-screen")), [HIDDEN]);
  assert.deepEqual(await heard(() => { win.hide(); win.showInactive(); }), [HIDDEN]);
  assert.deepEqual(await heard(() => h.powerMonitor.emit("unlock-screen")), [SHOWN]);
  win.hide();
  assert.deepEqual(await heard(() => h.powerMonitor.emit("unlock-screen")), []);
  // The Ask app's Quit ends the listening and leaves the panel where it is.
  win.showInactive();
  await settled();
  assert.deepEqual(await heard(() => h.agent.askAppQuit()), [HIDDEN, SHOWN]);
  h.agent.dispose();
});

test("a document that loads while its window is hidden or the screen is locked is told so once, on its first report", BOUNDED, async () => {
  for (const [name, away] of [
    ["hidden", (h) => h.panel().hide()],
    ["locked", (h) => h.powerMonitor.emit("lock-screen")],
  ]) {
    const h = await turnedOn();
    h.agent.ask();
    const wc = h.panel().webContents;
    // Before the page listens: what the shell says now reaches nobody.
    away(h);
    await wc.loaded;
    wc.emit("did-finish-load");
    wc.sent.length = 0;
    const report = () => h.invoke("desktop-agent:state", wc, { live: false, listening: false });
    assert.equal(await report(), true);
    assert.deepEqual(sentChannels(wc), [HIDDEN], name);
    await report();
    assert.deepEqual(sentChannels(wc), [HIDDEN], `${name}, once`);
    h.agent.dispose();
  }
  const h = await turnedOn();
  const wc = (await liveRun(h)).webContents;
  assert.ok(!sentChannels(wc).includes(HIDDEN), "a shown panel's first report is told nothing");
  h.agent.dispose();
});
