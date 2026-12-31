const { readFileSync: readSource } = require("./source-with-owners");
// Regression tests for #6373: the desktop app stole window focus on every
// gateway reconnect. The liveness-recovery paths (remote-tunnel reconnect,
// adopted-gateway recovery, wedged-gateway respawn) called win.show()
// unconditionally, and on macOS BrowserWindow.show() raises AND focuses — so
// every screen lock/unlock (which drops an SSH tunnel) yanked the app over
// whatever the user was working in.
//
// The rule under test:
//   - cold launch / user-initiated connects keep the historical raise (show()),
//   - liveness reconnects touch NOTHING while self-healing — no raise, no
//     focus, no un-minimize, no re-surfacing of a window the user hid to tray
//     (the splash loads fine into a background/hidden window),
//   - ESCALATION: any state that genuinely needs the user (token prompt,
//     failure dialog, terminal unrecoverable-gateway dialog) does a FULL
//     reveal at the point it is reached, on any path — an invisible prompt
//     would park recovery forever.
// revealWindowForConnect (gateway-recovery.js) carries the silent-vs-raise
// decision; source-level pins verify the gateway supervisor wires every
// liveness path through it and keeps the escalation reveals reconnect-guarded.

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { revealWindowForConnect } = require("../gateway-recovery");
const {
  hideToTray,
  cancelPendingTrayHide,
  POST_LEAVE_SETTLE_MS,
  HIDE_REASSERT_MS,
} = require("../hide-to-tray");

// The gateway supervisor's source: the runtime/gateway/ owners that define code
// these pins read, then the facade, as one text because the pins hold over all of
// it.
const SUPERVISOR_FILES = [
  "runtime/gateway/home-lock.js",
  "runtime/gateway/successor-handoff.js",
  "runtime/gateway/failure-dialog.js",
  "runtime/gateway/holder-decision.js",
  "runtime/gateway/shutdown.js",
  "runtime/gateway/reconnect.js",
  "gateway-supervisor.js",
];

function fakeWin() {
  const calls = [];
  return {
    calls,
    show: () => calls.push("show"),
    showInactive: () => calls.push("showInactive"),
    focus: () => calls.push("focus"),
    restore: () => calls.push("restore"),
  };
}

describe("revealWindowForConnect", () => {
  // Cold launch and user-initiated connects (app boot, dialog Retry, a new
  // connection window) must keep raising exactly as before the fix.
  it("raises via show() when not a reconnect (explicit false)", () => {
    const win = fakeWin();
    revealWindowForConnect(win, { reconnect: false });
    assert.deepEqual(win.calls, ["show"]);
  });

  it("raises via show() when opts are omitted (default is the cold path)", () => {
    const win = fakeWin();
    revealWindowForConnect(win);
    assert.deepEqual(win.calls, ["show"]);
  });

  // The reported bug, closed as a class: a liveness reconnect must not touch
  // window state AT ALL — no show/showInactive/focus/restore. This also pins
  // that a tray-hidden window stays hidden and a minimized one stays minimized
  // (revealing "inactively" would still re-surface a deliberately hidden
  // window on every screen lock/unlock).
  it("touches nothing on a reconnect", () => {
    const win = fakeWin();
    revealWindowForConnect(win, { reconnect: true });
    assert.deepEqual(win.calls, []);
  });

  // A launch for the Ask app's kirocrew://ask: the person asked for the panel,
  // so the window built hidden stays so until they open it.
  it("touches nothing for a launch that keeps its window hidden", () => {
    const win = fakeWin();
    revealWindowForConnect(win, { hidden: true });
    assert.deepEqual(win.calls, []);
  });
});

describe("gateway supervisor wiring (source pins)", () => {
  const MAIN_JS = readSource(path.join(__dirname, "..", "main.js"), "utf8");
  const IPC_REGISTRAR_JS = readSource(
    path.join(__dirname, "..", "ipc-registrar.js"),
    "utf8",
  );
  const SUPERVISOR_JS = SUPERVISOR_FILES
    .map((file) => readSource(path.join(__dirname, "..", file), "utf8"))
    .join("\n");

  // Supervisor-owned functions are nested one level inside the factory. Their
  // closing brace is therefore the first one at two-space indentation.
  const fnBody = (name) => {
    const m = SUPERVISOR_JS.match(
      new RegExp(`(?:async )?function ${name}\\([\\s\\S]*?\\n  \\}`),
    );
    assert.ok(m, `gateway-supervisor.js must define function ${name}`);
    return m[0];
  };

  // Assert a function body performs no window reveal/raise of any kind —
  // including through the escalation helper (the self-healing stretch of a
  // liveness path must stay fully silent; escalation belongs to the
  // needs-user states inside showLoadingThenConnect / the terminal dialog).
  const assertNoReveal = (body, name) => {
    for (const receiver of ["win", "window"]) {
      for (const call of ["show()", "showInactive()", "focus()", "restore()"]) {
        assert.ok(
          !body.includes(`${receiver}.${call}`),
          `${name} must not call ${receiver}.${call} on a liveness path`,
        );
      }
    }
    assert.ok(
      !body.includes("revealForUserDecision("),
      `${name} must not invoke the escalation reveal while self-healing`,
    );
  };

  it("imports revealWindowForConnect from gateway-recovery", () => {
    assert.match(
      SUPERVISOR_JS,
      /revealWindowForConnect,[\s\S]*?\} = require\("\.\/gateway-recovery"\)/,
    );
  });

  it("reconnectExternalGateway performs no reveal at all", () => {
    assertNoReveal(fnBody("reconnectExternalGateway"), "reconnectExternalGateway");
  });

  it("reconnectOrRespawnAdoptedGateway performs no reveal at all", () => {
    assertNoReveal(fnBody("reconnectOrRespawnAdoptedGateway"), "reconnectOrRespawnAdoptedGateway");
  });

  // Liveness recovery must resolve the incumbent from a SOCKET-INDEPENDENT
  // source: a draining gateway releases its socket while still holding
  // gateway.lock, so the socket snapshot can never name it. One snapshot, then
  // the CLI's lock-holder probe; while the incumbent stays unnameable the whole
  // capture is retried on a capped backoff instead of ending on the terminal
  // dialog.
  it("reconnectOrRespawnAdoptedGateway keeps recovering while the incumbent is unnameable", () => {
    const body = fnBody("reconnectOrRespawnAdoptedGateway");
    assert.match(
      body,
      /recoverIncumbentWithBackoff\(\{\s*capture: \(\) => snapshotIncumbentForRespawn\(/,
      "the incumbent capture must run inside the backoff loop",
    );
    assert.match(
      body,
      /lockHolderProbe:\s*\(\)\s*=>\s*probeLockHolderPid\(\)/,
      "liveness recovery must fall back to the socket-independent lock-holder probe",
    );
    assert.doesNotMatch(
      body,
      /verdict === "unverified"[\s\S]*?showUnrecoverableGatewayError\(window, PORT, \{ probeFailed: true \}\)/,
      "an unnameable incumbent must not end liveness recovery on the terminal dialog",
    );
    // A probe that refuses cannot heal by waiting, so it ends on the
    // probe-failed dialog rather than on the retry status line.
    assert.match(
      body,
      /if \(capture\.verdict === "refused"\) \{[\s\S]*?return showUnrecoverableGatewayError\(window, PORT, \{ probeFailed: true \}\);/,
      "a refused lock probe must end liveness recovery on the probe-failed dialog",
    );
    // A captured PID still drives waitForIncumbentExit so the lock is released
    // before spawning; a "released" lock means nothing to wait on.
    assert.match(
      body,
      /const incumbentPids = capture\.verdict === "released" \? null : capture\.pids[\s\S]*?waitForIncumbentExit\(incumbentPids/,
      "the resolved PID must drive waitForIncumbentExit so the lock is released before spawning",
    );
  });

  // The probe itself must reach the backend's maintained lock_holder oracle
  // through the CLI, not reimplement lock reading in JS.
  it("probeLockHolderPid invokes the kirocrew gateway-pid CLI probe", () => {
    const body = fnBody("probeLockHolderPid");
    assert.match(
      body,
      /gatewayCliInvocation\(\s*bin,[^;]*\["gateway-pid"\],?\s*path,?\s*\)/,
      "the lock-holder probe must invoke `kirocrew gateway-pid` through the Windows-safe helper",
    );
    assert.match(
      body,
      /Number\.isInteger\(port\) && port > 0 \? \["gateway-pid", "--port", String\(port\)\] : \["gateway-pid"\]/,
      "`--port` is passed only for a real port, so every other caller keeps the bare probe",
    );
    assert.match(
      body,
      /execFile\(probeBin,\s*probeArgs/,
      "the probe must execFile the resolved (bin, args) so a bundled kirocrew.cmd is unwrapped to python.exe",
    );
    assert.match(body, /payload\.holder === "nobody"[\s\S]*?verdict: "released"/, "holder=nobody maps to the lock-released verdict");
    assert.match(body, /payload\.holder === "process"[\s\S]*?verdict: "captured"/, "holder=process maps to the captured verdict");
    assert.match(body, /payload\.holder === "held"[\s\S]*?verdict: "held"/, "holder=held maps to the held verdict (the Windows mandatory-lock case)");
    assert.match(
      body,
      /if \(IS_WIN && app\.isPackaged && isPathFallback\(bin\)\) \{[\s\S]*?verdict: "refused"[\s\S]*?execFile\(probeBin/,
      "a packaged Windows app must refuse to run a PATH-fallback kirocrew before execFile, as spawnGateway does, and say so as refused",
    );
  });

  // The adopt-time drain path has the same race and the same backoff, and the
  // same terminal exit for a refused probe.
  it("the drain path keeps recovering while the incumbent is unnameable", () => {
    assert.match(
      SUPERVISOR_JS,
      /drainCapture = await recoverIncumbentWithBackoff\(\{\s*capture: \(\) => snapshotIncumbentForRespawn\([\s\S]*?lockHolderProbe:\s*\(\)\s*=>\s*probeLockHolderPid\(\)[\s\S]*?cancelled: \(\) => quitting\(\) \|\| Boolean\(mainWindow\(\)\?\.isDestroyed\(\)\)/,
      "the drain branch must retry the capture on the backoff, cancelled by quitting or a destroyed window",
    );
    assert.doesNotMatch(SUPERVISOR_JS, /drainCapture\.verdict === "unverified"/, "the drain path must not refuse on an unnameable incumbent");
    assert.match(
      SUPERVISOR_JS,
      /if \(drainCapture\.verdict === "refused"\) \{[\s\S]*?return "probe-failed";/,
      "a refused lock probe must end the drain on the probe-failed outcome",
    );
  });

  it("both backoff loops show the shared retry status on the splash", () => {
    const uses = SUPERVISOR_JS.match(/onWaiting: \(\) => sendStatus\(INCUMBENT_RETRY_STATUS\)/g) || [];
    assert.equal(uses.length, 2, "liveness and drain must both report the wait on the splash");
  });

  it("showLoadingThenConnect routes its initial reveal through the helper", () => {
    const body = fnBody("showLoadingThenConnect");
    assert.match(
      body,
      /async function showLoadingThenConnect\([\s\S]*?\{ reconnect = false, hidden = false, initialPath = "", beforeNavigate, splash, early \} = \{\},[\s\S]*?\)/,
    );
    assert.match(body, /revealWindowForConnect\(window, \{ reconnect, hidden \}\)/);
  });

  // ESCALATION: inside showLoadingThenConnect the needs-user states (token
  // prompt, failure dialog) must do a FULL reveal — reconnect-guarded — via
  // revealForUserDecision. No bare win.show() may remain (it would skip the
  // deferred-tray-hide cancel and the un-minimize). The token-prompt reveal
  // must precede exitImmersiveModes: leaving fullscreen fires a deferred
  // tray-hide's listener, so the cancel inside the reveal has to come first.
  // ESCALATION: inside showLoadingThenConnect the needs-user states (token
  // prompt, failure dialog) must do a FULL reveal — unconditional, because a
  // window can be hidden on any path by the time input is needed, and the
  // reveal is idempotent when visible. No bare win.show() may remain (it
  // would skip the deferred-tray-hide cancel and the un-minimize). The
  // token-prompt reveal must precede exitImmersiveModes: leaving fullscreen
  // fires a deferred tray-hide's listener, so the cancel has to come first.
  it("showLoadingThenConnect escalates needs-user states via the full reveal", () => {
    const body = fnBody("showLoadingThenConnect");
    assert.ok(
      !body.includes("window.show()"),
      "no bare window.show() inside showLoadingThenConnect",
    );
    const REVEAL = "revealForUserDecision(window);";
    // One reveal in the token-prompt branch, BEFORE exitImmersiveModes.
    const immersive = body.indexOf("leaveImmersiveModes(window);");
    const tokenReveal = body.indexOf(REVEAL);
    assert.ok(tokenReveal !== -1 && immersive !== -1 && tokenReveal < immersive,
      "token-prompt reveal must exist and run before exitImmersiveModes");
    assert.match(
      SUPERVISOR_JS,
      /const leaveImmersiveModes = typeof exitImmersiveModes === "function"[\s\S]*?\? exitImmersiveModes/,
      "the immersive-mode alias must remain backed by the injected helper",
    );
    // And one in the failure-dialog branch: inside the catch, before the modal
    // actually opens (match the awaited call, not comment mentions of it).
    const catchStart = body.indexOf("} catch (error) {");
    const dialog = body.indexOf("await showGatewayErrorDialog(", catchStart);
    const dialogReveal = body.indexOf(REVEAL, catchStart);
    assert.ok(catchStart !== -1 && dialogReveal !== -1 && dialog !== -1 && dialogReveal < dialog,
      "failure-dialog reveal must sit in the catch branch, before the modal opens");
  });

  // The escalation reveal must follow the repo's full show idiom
  // (hide-to-tray.js contract): cancel the deferred hide, unhide the app,
  // un-minimize, show, focus, and steal macOS app activation (a background
  // app's window rises without keyboard focus otherwise — same as the
  // global-hotkey summon). The unhide sits before window.show() because a
  // fullscreen tray-close hides the whole app and a hidden app ignores
  // window.show(); the same ordering showMainWindow uses.
  it("revealForUserDecision performs the full reveal idiom", () => {
    const body = fnBody("revealForUserDecision");
    const order = [
      "cancelTrayHide(window)",
      'if (IS_MAC && typeof app.show === "function") app.show()',
      "if (window.isMinimized()) window.restore()",
      "window.show()",
      "window.focus()",
      "if (IS_MAC) app.focus({ steal: true })",
    ].map((s) => body.indexOf(s));
    assert.ok(order.every((i) => i !== -1), `full reveal idiom missing a step: ${body}`);
    assert.deepEqual([...order].sort((a, b) => a - b), order, "reveal steps out of order");
    assert.match(body, /quitting\(\)\) return;/, "reveal must bail during app quit");
    assert.match(
      SUPERVISOR_JS,
      /const cancelTrayHide = typeof cancelPendingTrayHide === "function"[\s\S]*?\? cancelPendingTrayHide/,
      "the reveal alias must remain backed by the injected tray-hide canceler",
    );
    const composition = MAIN_JS.match(
      /const gateway = createGatewaySupervisor\(\{[\s\S]*?\n\}\);/,
    );
    assert.ok(composition, "main.js must construct the gateway supervisor");
    assert.match(
      composition[0],
      /isQuitting: \(\) => isQuitting,[\s\S]*?cancelPendingTrayHide,[\s\S]*?exitImmersiveModes,/,
      "main.js must inject quit state and both full-reveal helpers",
    );
  });

  // revealForUserDecision evaluated as written, with its closure names
  // (cancelTrayHide, mainWindow, quitting, IS_MAC, app) supplied, so the
  // assertion is about behaviour on a fake hidden app rather than source text.
  function revealFn({
    mac,
    app,
    getMainWindow = () => null,
    cancelTrayHide = () => {},
  }) {
    const body = fnBody("revealForUserDecision");
    const context = {
      cancelTrayHide,
      mainWindow: getMainWindow,
      quitting: () => false,
      IS_MAC: mac,
      app,
    };
    vm.runInNewContext(`${body}; this.reveal = revealForUserDecision;`, context);
    return context.reveal;
  }

  function hiddenWindow() {
    const calls = [];
    return {
      calls,
      isDestroyed: () => false,
      isMinimized: () => false,
      restore: () => calls.push("window.restore"),
      show: () => calls.push("window.show"),
      focus: () => calls.push("window.focus"),
    };
  }

  function fullScreenTrayWindow() {
    let fullScreen = true;
    const listeners = new Map();
    return {
      isDestroyed: () => false,
      isFullScreen: () => fullScreen,
      setFullScreen: (value) => { fullScreen = value; },
      once: (event, listener) => listeners.set(event, listener),
      off: (event, listener) => {
        if (listeners.get(event) === listener) listeners.delete(event);
      },
      emitLeaveFullScreen: () => listeners.get("leave-full-screen")?.(),
    };
  }

  function controlledTimers() {
    const scheduled = [];
    return {
      scheduled,
      setTimeoutFn: (fn, ms) => {
        const handle = {
          fn,
          ms,
          cleared: false,
          unref() { return this; },
        };
        scheduled.push(handle);
        return handle;
      },
      clearTimeoutFn: (handle) => { handle.cleared = true; },
      fire: (ms) => {
        const handle = scheduled.find((timer) => timer.ms === ms && !timer.cleared);
        assert.ok(handle, `expected a live ${ms}ms timer`);
        handle.cleared = true;
        handle.fn();
      },
      fireAll: () => {
        for (;;) {
          const handle = scheduled.find((timer) => !timer.cleared);
          if (!handle) return;
          handle.cleared = true;
          handle.fn();
        }
      },
    };
  }

  it("cancels a main-window reassert before revealing a connection window", () => {
    const timers = controlledTimers();
    const primaryWindow = fullScreenTrayWindow();
    const connectionWindow = hiddenWindow();
    const appCalls = [];
    let appHidden = false;
    const app = {
      show: () => { appHidden = false; appCalls.push("app.show"); },
      focus: () => appCalls.push("app.focus"),
    };

    hideToTray(primaryWindow, {
      isMac: true,
      ...timers,
      hideAppFn: () => { appHidden = true; appCalls.push("app.hide"); },
    });
    primaryWindow.emitLeaveFullScreen();
    timers.fire(POST_LEAVE_SETTLE_MS);
    assert.equal(appHidden, true, "the main window's fullscreen close hid the app");
    assert.ok(
      timers.scheduled.some((timer) => timer.ms === HIDE_REASSERT_MS && !timer.cleared),
      "the main window owns a pending app-hide reassertion",
    );

    revealFn({
      mac: true,
      app,
      getMainWindow: () => primaryWindow,
      cancelTrayHide: cancelPendingTrayHide,
    })(connectionWindow);
    assert.equal(appHidden, false, "the needs-user connection window unhides the app");

    timers.fireAll();
    assert.equal(appHidden, false, "no pending main-window timer may hide the dialog again");
    assert.deepEqual(appCalls, ["app.hide", "app.show", "app.focus"]);
  });

  it("keeps same-window cancellation first and exactly once", () => {
    const win = hiddenWindow();
    const app = {
      show: () => win.calls.push("app.show"),
      focus: () => win.calls.push("app.focus"),
    };
    revealFn({
      mac: true,
      app,
      getMainWindow: () => win,
      cancelTrayHide: () => win.calls.push("cancel"),
    })(win);
    assert.deepEqual(
      win.calls,
      ["cancel", "app.show", "window.show", "window.focus", "app.focus"],
    );
  });

  it("ignores absent or destroyed main windows", () => {
    const destroyedMainWindow = { isDestroyed: () => true };
    for (const getMainWindow of [() => null, () => destroyedMainWindow]) {
      const win = hiddenWindow();
      const cancelled = [];
      revealFn({
        mac: false,
        app: {},
        getMainWindow,
        cancelTrayHide: (candidate) => cancelled.push(candidate),
      })(win);
      assert.deepEqual(cancelled, [win]);
    }
  });

  // A fullscreen tray-close leaves the app hidden. The needs-user dialogs
  // (token prompt, unrecoverable-gateway) reveal through this helper, so on
  // macOS the app must be unhidden BEFORE window.show() or the dialog parks
  // invisibly — the window's own show() records whether the app was still
  // hidden at that instant.
  it("revealForUserDecision unhides a hidden macOS app before showing its window", () => {
    let hidden = true;
    const win = hiddenWindow();
    const app = {
      show: () => { hidden = false; win.calls.push("app.show"); },
      focus: () => win.calls.push("app.focus"),
    };
    const appHiddenAtShow = [];
    const shownWhileHidden = win.show;
    win.show = () => { appHiddenAtShow.push(hidden); shownWhileHidden(); };
    revealFn({ mac: true, app })(win);
    assert.deepEqual(appHiddenAtShow, [false], "window.show() ran while the app was still hidden");
    assert.deepEqual(win.calls, ["app.show", "window.show", "window.focus", "app.focus"]);
  });

  // app.hide()/app.show() are macOS-only; elsewhere the reveal must not touch
  // application visibility.
  it("revealForUserDecision leaves app visibility alone off macOS", () => {
    const win = hiddenWindow();
    const app = {
      show: () => win.calls.push("app.show"),
      focus: () => win.calls.push("app.focus"),
    };
    revealFn({ mac: false, app })(win);
    assert.deepEqual(win.calls, ["window.show", "window.focus"]);
  });

  // Terminal escalation: showUnrecoverableGatewayError is called DIRECTLY from
  // liveness paths (not through showLoadingThenConnect), presents a modal
  // child of `win`, and every branch needs a human decision. It must fully
  // reveal its parent first — a modal under a tray-hidden parent parks
  // invisibly, and every button on that dialog quits the app.
  it("showUnrecoverableGatewayError reveals its parent before the modal", () => {
    const body = fnBody("showUnrecoverableGatewayError");
    const reveal = body.indexOf("revealForUserDecision(window)");
    const dialog = body.indexOf("showGatewayErrorDialog");
    assert.ok(reveal !== -1, "terminal error dialog must reveal its parent window");
    assert.ok(dialog !== -1 && reveal < dialog, "reveal must happen before the modal opens");
  });

  // Every liveness-recovery re-entry into the boot flow must be flagged as a
  // reconnect: an unflagged own-port call site would raise+focus on a
  // background reconnect. All liveness paths call with the BACKEND_URL
  // literal, so any such call missing the flag fails here.
  it("every liveness recovery path re-enters the boot flow with reconnect: true", () => {
    const unflagged = SUPERVISOR_JS.match(
      /showLoadingThenConnect\(window, BACKEND_URL\)/g,
    ) || [];
    assert.deepEqual(unflagged, [], "own-port showLoadingThenConnect call sites must pass a reconnect flag");
    const flagged = SUPERVISOR_JS.match(
      /showLoadingThenConnect\(window, BACKEND_URL, \{ reconnect: true \}\)/g,
    ) || [];
    assert.ok(flagged.length >= 4, `expected the liveness call sites to stay flagged, saw ${flagged.length}`);
  });

  // recoverWedgedGateway has two callers: the liveness monitor (silent) and
  // the failed-update-install path, where the user clicked Install and is
  // watching — that one must keep the raise. The flag is threaded through to
  // the boot-flow re-entry, and the install path must actually pass it.
  it("recoverWedgedGateway raises for user-initiated recovery, stays silent for liveness", () => {
    const body = fnBody("recoverWedgedGateway");
    assert.match(body, /async function recoverWedgedGateway\(window, \{ userInitiated = false \} = \{\}\)/);
    assert.match(
      body,
      /showLoadingThenConnect\(window, BACKEND_URL, \{\s*reconnect: !userInitiated,\s*\}\)/,
    );
    assert.match(
      SUPERVISOR_JS,
      /recoverWedgedGateway\(window, \{ userInitiated: true \}\)/,
    );
    assert.match(
      IPC_REGISTRAR_JS,
      /onInstallFailed:\s*\(\)\s*=>\s*\{[\s\S]{0,200}?gateway\.onInstallFailed\(\)/,
      "the updater failure hook must still reach supervisor recovery",
    );
  });

  // The cold-boot path must NOT be flagged — initial launch keeps its raise.
  it("cold launch still raises (boot call carries no reconnect flag)", () => {
    assert.match(
      MAIN_JS,
      /await gateway\.connect\(mainWindow, BACKEND_URL, \{\n    hidden: askLaunch \|\| openedBehind,\n    splash,\n    early,\n    beforeNavigate: async \(\) => \{\n      const cleared = await clearCacheOnUpgrade\(\{[\s\S]*?\n    \},\n  \}\);/,
      "the boot call's only options are the Ask launch's hidden window, its splash, its early page and the upgrade cache hook",
    );
    assert.match(
      SUPERVISOR_JS,
      /connect: showLoadingThenConnect/,
      "the composition root must call the boot flow whose reconnect default is false",
    );
  });
});
