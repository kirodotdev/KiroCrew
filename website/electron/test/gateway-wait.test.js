const { readFileSync: readSource } = require("./source-with-owners");
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const {
  DEFAULT_GATEWAY_WAIT_MS,
  LOCAL_GATEWAY_WAIT_MS,
  gatewayWaitTimeoutMs,
  isConnectionRefused,
  waitForGateway,
  FIRST_LOAD_READY_WAIT_MS,
  waitWhileGatewayStarts,
  describeGatewayFailure,
  describeSpawnedGatewayTimeout,
  isLiveSpawnedTimeout,
  tailLines,
  readLogTail,
  rotateLaunchLog,
  isPortInUse,
} = require("../gateway-wait");
const { SPAWN_MARKER } = require("../bundle-integrity");
const os = require("node:os");

// Synchronous fake clock + timer so poll loops resolve instantly and
// deterministically (no real waiting). setTimeoutFn advances the clock by the
// requested delay, so maxWaitMs is reached after a bounded number of polls.
function harness({
  checkBackend,
  getFailure = () => null,
  completeFailure,
  isWindowAlive = () => true,
  maxWaitMs = 30_000,
  pollIntervalMs = 500,
} = {}) {
  let t = 0;
  const statuses = [];
  const p = waitForGateway({
    checkBackend,
    getFailure,
    completeFailure,
    isWindowAlive,
    onStatus: (m) => statuses.push(m),
    now: () => t,
    setTimeoutFn: (fn, ms) => { t += ms; queueMicrotask(fn); },
    maxWaitMs,
    pollIntervalMs,
  });
  return { p, statuses };
}

// ── waitForGateway ──

test("waitForGateway resolves when the backend is healthy", async () => {
  const { p, statuses } = harness({ checkBackend: () => Promise.resolve() });
  await p;
  assert.ok(statuses.includes("Connected ✓"));
});

test("waitForGateway resolves after a few unhealthy polls", async () => {
  let n = 0;
  const { p } = harness({
    checkBackend: () => (++n < 3 ? Promise.reject(new Error("not yet")) : Promise.resolve()),
  });
  await p;
  assert.strictEqual(n, 3);
});

test("a fast poll sends the waiting line when it changes, once a second at most", async () => {
  let polls = 0;
  const { p, statuses } = harness({
    checkBackend: () => (++polls <= 25 ? Promise.reject(new Error("not yet")) : Promise.resolve()),
    maxWaitMs: 120_000,
    pollIntervalMs: 100,
  });
  await p;
  assert.strictEqual(polls, 26);
  assert.deepStrictEqual(statuses, [
    "Waiting for gateway… 0s of 120s",
    "Waiting for gateway… 1s of 120s",
    "Waiting for gateway… 2s of 120s",
    "Waiting for gateway… 3s of 120s",
    "Connected ✓",
  ]);
});

test("isConnectionRefused: true only when every address dialed refused", () => {
  const failure = (code) => Object.assign(new Error(String(code)), { code });
  assert.strictEqual(isConnectionRefused(failure("ECONNREFUSED")), true);
  assert.strictEqual(isConnectionRefused(
    new AggregateError([failure("ECONNREFUSED"), failure("ECONNREFUSED")]),
  ), true);
  assert.strictEqual(isConnectionRefused(
    Object.assign(new AggregateError([failure("ETIMEDOUT"), failure("ECONNREFUSED")]), { code: "ECONNREFUSED" }),
  ), false);
  for (const other of [failure("ECONNRESET"), new Error("status 503"), undefined, null]) {
    assert.strictEqual(isConnectionRefused(other), false);
  }
});

test("a local cold start stays on the splash past the ordinary deadline", async () => {
  let polls = 0;
  const maxWaitMs = gatewayWaitTimeoutMs({ watchSpawn: true });
  const { p } = harness({
    // 110 failed 500ms polls model a 55-second packaged cold start.
    checkBackend: () => (++polls <= 110
      ? Promise.reject(new Error("not yet"))
      : Promise.resolve()),
    maxWaitMs,
  });

  await p;
  assert.strictEqual(polls, 111);
  assert.ok(maxWaitMs > DEFAULT_GATEWAY_WAIT_MS);
});

test("gateway wait policy extends only the primary local gateway", () => {
  assert.strictEqual(
    gatewayWaitTimeoutMs({ watchSpawn: true }),
    LOCAL_GATEWAY_WAIT_MS,
  );
  assert.strictEqual(
    gatewayWaitTimeoutMs({ watchSpawn: false }),
    DEFAULT_GATEWAY_WAIT_MS,
  );
});

test("the supervisor extends the deadline only for a gateway it spawned", () => {
  const supervisor = readSource(
    path.join(__dirname, "..", "gateway-supervisor.js"),
    "utf8",
  );
  assert.match(
    supervisor,
    /const ownChild = watchSpawn && gatewayOwnership === "spawned";[\s\S]*?gatewayWaitTimeoutMs\(\{\s*watchSpawn: ownChild,/,
  );
});

test("waitForGateway fails fast when the spawned gateway exited (no health polling)", async () => {
  const failure = { code: 1, signal: null };
  let polls = 0;
  const { p } = harness({
    checkBackend: () => { polls++; return Promise.reject(new Error("dead port")); },
    getFailure: () => failure,
    maxWaitMs: 30_000,
  });
  await assert.rejects(p, (e) => {
    assert.strictEqual(e.kind, "failed");
    assert.deepStrictEqual(e.failure, failure);
    return true;
  });
  // The failure short-circuits before any health probe — we did NOT poll a dead
  // port toward the 30s timeout.
  assert.strictEqual(polls, 0);
});

for (const [name, completeFailure, expected] of [
  ["the completed record is what it reports", async (record) => ({ error: `${record.code} explained` }), /1 explained/],
  ["a completion that fails leaves the record as it was", async () => { throw new Error("no lsof"); }, /exited on launch \(code 1\)/],
]) {
  test(`waitForGateway asks for the full failure record once: ${name}`, async () => {
    const asked = [];
    const { p } = harness({
      checkBackend: () => Promise.reject(new Error("dead port")),
      getFailure: () => ({ code: 1, signal: null }),
      completeFailure: (record) => { asked.push(record.code); return completeFailure(record); },
    });
    await assert.rejects(p, (e) => {
      assert.strictEqual(e.kind, "failed");
      assert.match(e.message, expected);
      assert.strictEqual(e.message, describeGatewayFailure(e.failure));
      return true;
    });
    assert.deepStrictEqual(asked, [1]);
  });
}

test("waitForGateway checks the failure flag before the timeout", async () => {
  const { p } = harness({
    checkBackend: () => Promise.reject(new Error("no")),
    getFailure: () => ({ signal: "SIGKILL" }),
    maxWaitMs: -1, // already past the deadline; failure must still win
  });
  await assert.rejects(p, (e) => e.kind === "failed");
});

test("waitForGateway times out when never healthy and no failure", async () => {
  const { p } = harness({
    checkBackend: () => Promise.reject(new Error("no")),
    getFailure: () => null,
    maxWaitMs: 2000,
    pollIntervalMs: 500,
  });
  await assert.rejects(p, (e) => e.kind === "timeout");
});

test("waitForGateway aborts when the window is gone", async () => {
  const { p } = harness({
    checkBackend: () => Promise.resolve(),
    isWindowAlive: () => false,
  });
  await assert.rejects(p, (e) => e.kind === "window-closed");
});

// ── describeGatewayFailure ──

// An incomplete bundle is not a launch failure: the installer is still writing
// the backend. Prefixing "could not be launched" would open with failure
// vocabulary under a title that says the install is still finishing.
test("describeGatewayFailure: an incomplete bundle passes its message through bare", () => {
  const msg = "Kiro Crew's bundled Python runtime is still being installed — retry.";
  assert.strictEqual(describeGatewayFailure({ error: msg, incompleteBundle: true }), msg);
});

test("describeGatewayFailure: an ordinary spawn error keeps the launch-failure prefix", () => {
  assert.match(describeGatewayFailure({ error: "EACCES" }), /could not be launched/);
});

test("describeGatewayFailure: exit code", () => {
  assert.match(describeGatewayFailure({ code: 1, signal: null }), /code 1/);
});

test("describeGatewayFailure: the disabled case names the port and both ways out", () => {
  const s = describeGatewayFailure({ disabled: true, port: 5476 });
  assert.match(s, /5476/);
  assert.match(s, /set not to start one on this machine/);
  assert.match(s, /start one here/);
  // Must NOT send the user to Settings: that page is served by the gateway that
  // is not running, so the instruction would be unreachable exactly when shown.
  assert.doesNotMatch(s, /Settings/);
  // Nothing was launched, so wording that sends the user hunting a crash or a
  // launch log is wrong for this case.
  assert.doesNotMatch(s, /could not be launched|exited on launch|failed to start/);
});

// #6138: with the launch aimed at a configured remote crew, this text must name
// that target and must NOT offer to start a gateway here -- the spawn binds the
// crew's own port, so the offer the dialog hides cannot be promised in words.
test("describeGatewayFailure: a remote target is named, not the generic wording", () => {
  const s = describeGatewayFailure({ disabled: true, port: 7778, remoteHost: "a.example.com" });
  assert.match(s, /a\.example\.com/);
  assert.match(s, /7778/);
  assert.match(s, /set not to start a gateway on this machine/);
  assert.doesNotMatch(s, /start one here/);
  assert.doesNotMatch(s, /Settings/);
  assert.doesNotMatch(s, /could not be launched|exited on launch|failed to start/);
});

// The page that owns the choice is served by a gateway, so the dialog's button is
// the ordinary way back. The message names exactly one exit: the composer already
// knows which one it is rendering, so making the reader resolve a branch at the
// moment of failure hands them work the system had already done.
test("describeGatewayFailure: an offered button is the named exit", () => {
  const s = describeGatewayFailure({
    disabled: true, port: 7778, remoteHost: "a.example.com", canStartHere: true,
  });
  assert.match(s, /choose Start Local Gateway/);
  // The button restarts the app rather than binding this port, and a user who is
  // not told that reads the restart as a crash.
  assert.match(s, /restarts the app/);
  // "a port it can serve here" made a reader carry two senses of "port" and two
  // of "local" through one paragraph, the crew's own and this machine's.
  assert.match(s, /free port on this computer/);
  // The button writes a setting that persists, and a reader who cannot see how to
  // undo it reads the only offered exit as a one-way door. Settings is reachable
  // once a gateway serves, which is exactly the state the button produces, so the
  // way back belongs in the sentence that asks for the click.
  assert.match(s, /turn that setting back off in Settings/);
  // The reader clicked hesitantly, unsure whether their work lives on the other
  // machine and would vanish. The button starts a second, separate gateway, so
  // the sentence that asks for the click says what happens to the crew's sessions.
  assert.match(s, /sessions on a\.example\.com/);
  assert.match(s, /stay there/);
  // Retry is ambiguous once a dialog carries two failures, so the crew advice
  // names what retrying reaches.
  assert.match(s, /retry to reach a\.example\.com/);
  // Naming the manual route beside an offered button is what sent users through
  // it unnecessarily.
  assert.doesNotMatch(s, /KIROCREW_PORT/);
});

// Both remaining states withhold the button, and they must not share wording: a
// user who clicked it and watched the restart run is told something they know to
// be false if the message says restarting is unavailable.
test("describeGatewayFailure: the post-click states drop the clause the click made false", () => {
  // Using the button turns the setting on, so "set not to start a gateway on this
  // machine" is false afterwards. A paragraph asserting that AND "the setting
  // stays on" cannot be reconciled by a reader, and it lands exactly where they
  // need the exit. Both post-click states describe the launch instead.
  const base = { disabled: true, port: 7778, remoteHost: "a.example.com", canStartHere: false };
  for (const [label, extra] of [
    ["busy port", { canStartHere: true, localStartPortBusy: 5476 }],
    ["failed attempt", { localStartFailed: true }],
  ]) {
    const s = describeGatewayFailure({ ...base, ...extra });
    assert.match(s, /setting stays on/, label);
    assert.doesNotMatch(s, /set not to start a gateway/, label);
    assert.match(s, /this launch did not start one here/, label);
  }
  // Before any click the clause is true and stays.
  const offered = describeGatewayFailure({ ...base, canStartHere: true });
  assert.match(offered, /set not to start a gateway/);
  assert.doesNotMatch(offered, /this launch did not start one here/);
});

test("describeGatewayFailure: a lost restart outranks a port that was busy earlier", () => {
  // The record survives every attempt. A run that reached a restart and lost it
  // is the newer fact, so reporting the earlier busy port would send the user to
  // a button this failure has just withdrawn.
  const s = describeGatewayFailure({
    disabled: true, port: 7778, remoteHost: "a.example.com",
    canStartHere: false, localStartFailed: true, localStartPortBusy: 5476,
  });
  assert.match(s, /did not finish/);
  assert.doesNotMatch(s, /did not begin/);
  assert.doesNotMatch(s, /choose Start Local Gateway again/);
});

test("describeGatewayFailure: an occupied port is named, not reported as a failed restart", () => {
  const s = describeGatewayFailure({
    disabled: true, port: 7778, remoteHost: "a.example.com",
    canStartHere: true, localStartPortBusy: 5476,
  });
  // The port is the actionable fact, and it is not this app's port.
  assert.match(s, /port 5476/);
  assert.match(s, /did not begin/);
  // The title names the crew's port, so this one says which machine it is on:
  // two bare numbers in one dialog read as one.
  assert.match(s, /port 5476 on this computer/);
  // "the setting" is a guess at which setting; name it.
  assert.match(s, /"Run a local gateway" setting stays on/);
  // Same reason the failed attempt leads: the reopened dialog must not look
  // unchanged.
  assert.ok(s.startsWith("Starting a local gateway here did not begin"));
  // Nothing restarted, so the wording for a restart that ran must not appear.
  assert.doesNotMatch(s, /did not finish/);
  assert.doesNotMatch(s, /restarted app never served one/);
  // Freeing the port makes the same click work, so the button is still named.
  assert.match(s, /choose Start Local Gateway again/);
  // "Stop whatever is on port 5476" is an instruction only a reader who already
  // knows how to find a listener can carry out; for everyone else it is the one
  // exit this state names and it is unusable. So the likeliest occupant is named
  // -- an orphan from a terminal-started Kiro Crew, which is also what the
  // retired-flag path says produces it -- together with an action anyone can take.
  assert.match(s, /another Kiro Crew started from a terminal/);
  assert.match(s, /quit that one/);
  assert.doesNotMatch(s, /Stop whatever is on port/);
});

test("describeGatewayFailure: a failed local-start attempt is acknowledged, not denied", () => {
  const s = describeGatewayFailure({
    disabled: true, port: 7778, remoteHost: "a.example.com",
    canStartHere: false, localStartFailed: true,
  });
  assert.match(s, /did not finish/);
  assert.match(s, /"Run a local gateway" setting stays on/);
  // The remedy has to name the control that carries it out. "launching Kiro Crew
  // again" left a reader unsure whether Quit was the way to do that, or whether
  // the missing button was an accident.
  assert.match(s, /choose Start Local Gateway to try again/);
  assert.doesNotMatch(s, /choose Quit and then open Kiro Crew again/);
  // The acknowledgement has to LEAD. Every branch shares the crew advice, so a
  // reopened dialog that starts with it repeats three identical sentences and
  // reads as nothing having happened, which buries the one thing that changed.
  const acknowledged = s.indexOf("did not finish");
  const crewAdvice = s.indexOf("Nothing is answering at");
  assert.ok(acknowledged >= 0 && crewAdvice >= 0, "both parts present");
  assert.ok(
    acknowledged < crewAdvice,
    "the acknowledgement must precede the shared crew advice",
  );
  assert.ok(s.startsWith("Starting a local gateway here did not finish"));
  // Denying the attempt is the defect: the restart did happen.
  assert.doesNotMatch(s, /not available here/);
});

test("describeGatewayFailure: a withheld button leaves the explicit-port route", () => {
  const s = describeGatewayFailure({
    disabled: true, port: 7778, remoteHost: "a.example.com", canStartHere: false,
  });
  assert.match(s, /KIROCREW_PORT/);
  assert.match(s, /no remote host configured/);
  // A variable name alone is not an instruction: the reader has to be told where
  // to set it, or the only exit this state offers is one they cannot carry out.
  assert.match(s, /from a terminal/);
  assert.match(s, /environment variable/);
  // Offering a button this dialog is not rendering sends the user hunting for it.
  assert.doesNotMatch(s, /Start Local Gateway/);
  // This state never ran a restart, so it must not borrow the wording that
  // acknowledges one.
  assert.doesNotMatch(s, /did not finish/);
});

test("describeGatewayFailure: the remote-side instruction names the tunnel", () => {
  // "the connection that reaches it" is vague at the moment of failure.
  const s = describeGatewayFailure({ disabled: true, port: 7778, remoteHost: "a.example.com" });
  assert.match(s, /tunnel or port-forward/);
});

test("describeGatewayFailure: title and body agree on 'answering at'", () => {
  // The dialog title reads "nothing answering at host:port"; the body said
  // "for", which reads as two different facts about the same target.
  const s = describeGatewayFailure({ disabled: true, port: 7778, remoteHost: "a.example.com" });
  assert.match(s, /answering at a\.example\.com/);
  assert.doesNotMatch(s, /answering for/);
});

test("describeGatewayFailure: an empty remoteHost keeps the local-start wording", () => {
  // The field is absent on every pre-existing caller, and a cleared host entry
  // stores "", so neither may change which of the two texts is chosen.
  for (const failure of [
    { disabled: true, port: 5476 },
    { disabled: true, port: 5476, remoteHost: "" },
  ]) {
    assert.match(describeGatewayFailure(failure), /start one here/);
  }
});

// #6138: the crew binds its OWN port on its own machine (effectivePort =
// remotePort || tokenPort || PORT), so naming the local end would send the user
// to check a port nothing over there was ever expected to serve.
test("describeGatewayFailure: a distinct remote port is the one to go and check", () => {
  const s = describeGatewayFailure({
    disabled: true,
    port: 5477,
    remoteHost: "a.example.com",
    remotePort: "9000",
  });
  assert.match(s, /a\.example\.com:9000/);
  // The local end stays visible, because that is the port the tunnel must land on.
  assert.match(s, /local port 5477/);
  assert.doesNotMatch(s, /a\.example\.com:5477/);
  assert.doesNotMatch(s, /start one here/);
});

test("describeGatewayFailure: no remotePort falls back to the shared port form", () => {
  // The field is optional and a cleared entry stores "", so both must read as
  // "the crew is on this same port" rather than rendering an empty target.
  for (const remotePort of [undefined, ""]) {
    const s = describeGatewayFailure({
      disabled: true, port: 7778, remoteHost: "a.example.com", remotePort,
    });
    assert.match(s, /a\.example\.com on port 7778/);
    // The two-port target form, not the words in isolation: "local port" also
    // reads naturally in ordinary advice, and a guard that catches that instead
    // reports a collision with prose as a rendering bug.
    assert.doesNotMatch(s, /reached through local port/);
    assert.doesNotMatch(s, /:undefined|: ,|::/);
  }
});

test("describeGatewayFailure: disabled wins over a stale error field", () => {
  // waitForGateway hands over whatever record it was given; the deliberate
  // no-spawn reason must not be reported as a launch failure.
  const s = describeGatewayFailure({ disabled: true, port: 7000, error: "spawn ENOENT" });
  assert.match(s, /7000/);
  assert.doesNotMatch(s, /ENOENT/);
});

test("describeGatewayFailure: SIGKILL carries the Gatekeeper + xattr hint", () => {
  const s = describeGatewayFailure({ signal: "SIGKILL" });
  assert.match(s, /Gatekeeper/);
  assert.match(s, /xattr -cr/);
});

test("describeGatewayFailure: spawn error", () => {
  const s = describeGatewayFailure({ error: "spawn ENOENT" });
  assert.match(s, /could not be launched/);
  assert.match(s, /spawn ENOENT/);
});

test("describeGatewayFailure: other signal", () => {
  assert.match(describeGatewayFailure({ signal: "SIGSEGV" }), /signal SIGSEGV/);
});

test("describeGatewayFailure: null", () => {
  assert.match(describeGatewayFailure(null), /failed to start/);
});

// A source file writes a dash as `--`, and that convention is invisible until
// the string is a sentence in a dialog, where it renders as two hyphens. The
// states this module words are the only prose the pre-dashboard UI has, so the
// substitution is pinned across all of them rather than at the two sites that
// carried it.
test("describeGatewayFailure: no state renders a literal double hyphen", () => {
  const remote = { disabled: true, port: 7778, remoteHost: "a.example.com" };
  const states = {
    offered: { ...remote, canStartHere: true },
    "busy port": { ...remote, canStartHere: true, localStartPortBusy: 5476 },
    "failed attempt": { ...remote, canStartHere: false, localStartFailed: true },
    "cannot restart": { ...remote, canStartHere: false },
    "crew on the target port": {
      ...remote,
      canStartHere: true,
      localStartBlocked: "crew-configured",
    },
    "crew on the target port, no restart": {
      ...remote,
      canStartHere: false,
      localStartBlocked: "crew-configured",
    },
    "foreign holder": { port: 5476, localStartBlocked: "foreign-holder" },
    "unreadable probe": { ...remote, canStartHere: true, localStartUnverifiable: 5476 },
  };
  for (const [name, failure] of Object.entries(states)) {
    const s = describeGatewayFailure(failure);
    assert.ok(s.length > 0, `${name} produces a message`);
    assert.doesNotMatch(s, / -- /, `${name} must not render a literal double hyphen`);
  }
});

test("describeGatewayFailure: a crew on the target port names the button, not homework", () => {
  // The port is not busy and no attempt failed: it is the crew's own port, so a
  // gateway bound there would be taken for that crew by every per-port lookup.
  // Only a fresh process can take a different port, which is exactly what the
  // button does, so the remedy is the button and not an instruction the user
  // carries out by hand.
  const s = describeGatewayFailure({
    port: 7778,
    remoteHost: "a.example.com",
    localStartBlocked: "crew-configured",
    canStartHere: true,
  });
  assert.match(s, /a\.example\.com/, "the crew is named");
  assert.match(s, /this launch did not start one here/, "the setting is on; this launch started nothing");
  assert.doesNotMatch(s, /set not to start a gateway/, "and it must not say the setting is off");
  // Reservation, not mechanism: a cold reader reported not following "would be
  // taken for that crew", and what they act on is which port is unavailable.
  assert.match(s, /Port 7778 is reserved for reaching a\.example\.com/, "the port is named as reserved, with the crew");
  assert.doesNotMatch(s, /taken for that crew/, "the mechanism stays out of the message");
  assert.match(s, /\n\n/, "the local story is its own paragraph");
  assert.match(s, /choose Start Local Gateway, which starts one on a free port/, "the named exit is the button");
  assert.match(s, /setting stays on/);
});

test("describeGatewayFailure: without a restart it falls back to the explicit-port route", () => {
  // Same state on a machine whose executable cannot be re-execed, so the button
  // is withheld. The message must not name it, and the remaining route is the one
  // the user can take by hand.
  const s = describeGatewayFailure({
    port: 7778,
    remoteHost: "a.example.com",
    localStartBlocked: "crew-configured",
    canStartHere: false,
  });
  assert.doesNotMatch(s, /choose Start Local Gateway/, "a withheld button is not offered");
  assert.match(s, /KIROCREW_PORT/, "the manual route is named instead");
  assert.match(s, /reserved for reaching a\.example\.com/, "the reservation still travels with it");
  // Two states share this title and only this one withholds the button, so the
  // screen has to say why -- otherwise a reader cannot tell them apart at all.
  assert.match(
    s,
    /Restarting the app to pick a free port is not available here/,
    "the absent button is explained, not merely absent",
  );
});

test("describeGatewayFailure: a foreign holder asks only for the thing that frees the port", () => {
  // No crew is configured here, so Start Local Gateway does not re-exec and
  // cannot land the gateway elsewhere: it retries this same port, which is what
  // Retry does. Promising a free port would be a remedy this state cannot carry
  // out.
  const s = describeGatewayFailure({ port: 5476, localStartBlocked: "foreign-holder" });
  assert.match(s, /Port 5476/);
  assert.match(s, /served by a program this app did not start/);
  assert.match(s, /no remote crew saved for that port/);
  // It may BE a Kiro Crew gateway, reached over a tunnel, so saving its address
  // is the first remedy and must be named -- in words that say what the click
  // commits to, because a reader who cannot tell will not press it.
  assert.match(s, /choose Add Remote Crew and fill in its address/);
  assert.match(s, /you can change or clear it later/, "the commitment is reversible, and says so");
  assert.match(s, /If it is unrelated software, quit it and then retry/);
  assert.doesNotMatch(s, /free port/, "no port-moving promise this state cannot keep");
  assert.doesNotMatch(s, /set not to start a gateway/, "the setting is on");
});

test("describeGatewayFailure: a foreign holder is named, with the command that ends it", () => {
  // "Quit it" is no remedy when nothing says which program "it" is: a stale ssh
  // forward looks like any other program from here, so the owner probe's pid
  // and command are the only way the reader finds it.
  const s = describeGatewayFailure({
    port: 5476,
    localStartBlocked: "foreign-holder",
    holders: [{ pid: 1234, command: "ssh -N -L 5476:localhost:5476 build-host" }],
  });
  assert.match(s, /It is held by process 1234 \(ssh -N -L 5476:localhost:5476 build-host\)\./);
  assert.match(s, /SSH tunnel left running from an earlier connection, for example across a VPN reconnect/);
  assert.match(s, /\n\nTo end it from a terminal, run this, then retry:\nkill -TERM 1234$/);
  assert.doesNotMatch(s, /taskkill/, "a POSIX host is not given the Windows command");
});

test("describeGatewayFailure: on Windows each holder is ended with taskkill", () => {
  // Without /F taskkill only asks a program's own windows to close, and ssh.exe
  // has none, so /F is part of the command. One command covers every holder.
  const s = describeGatewayFailure({
    port: 5476,
    localStartBlocked: "foreign-holder",
    isWindows: true,
    holders: [
      { pid: 1234, command: "C:\\Windows\\System32\\OpenSSH\\ssh.exe -L 5476:localhost:5476 build-host" },
      { pid: 5678, command: null },
    ],
  });
  assert.match(s, /process 1234 \(C:\\Windows\\System32\\OpenSSH\\ssh\.exe -L 5476:localhost:5476 build-host\); process 5678, whose command could not be read\./);
  assert.match(s, /To end them from a terminal, run this, then retry:\ntaskkill \/PID 1234 \/PID 5678 \/F$/);
  assert.doesNotMatch(s, /kill -TERM/);
});

test("describeGatewayFailure: a holder whose command could not be read is still named by pid", () => {
  // A ps that failed or ran past its budget leaves the pid lsof found. That pid
  // is what the reader needs to look the program up or end it.
  const s = describeGatewayFailure({
    port: 5476,
    localStartBlocked: "foreign-holder",
    holders: [{ pid: 1234, command: null }],
  });
  assert.match(s, /It is held by process 1234, whose command could not be read\./);
  assert.match(s, /kill -TERM 1234$/);
});

test("describeGatewayFailure: a long holder command is shown on one line and cut", () => {
  const command = `/usr/bin/python3 ${"x".repeat(200)}\n\n--flag`;
  const s = describeGatewayFailure({
    port: 5476,
    localStartBlocked: "foreign-holder",
    holders: [{ pid: 1234, command }],
  });
  const named = s.match(/process 1234 \(([^)]*)\)/);
  assert.ok(named, "the holder is named with its command");
  const shown = named[1];
  assert.strictEqual(shown.length, 120);
  assert.ok(shown.startsWith("/usr/bin/python3 x"));
  assert.ok(shown.endsWith("..."));
  assert.doesNotMatch(shown, /\n/, "a holder's command cannot add a paragraph to the message");
});

test("describeGatewayFailure: an unreadable probe is not reported as a successor that never served", () => {
  // The restart ran and answered; what failed was this app's check of who holds
  // the port, and that outcome is a property of the host, so the same click
  // reaches the same place. The message therefore states what failed and names
  // quitting and reopening, which recovers because the setting is already stored.
  const s = describeGatewayFailure({
    disabled: true,
    port: 7778,
    remoteHost: "a.example.com",
    canStartHere: true,
    localStartUnverifiable: 5476,
  });
  assert.match(s, /got as far as answering on port 5476/, "the attempt is acknowledged");
  assert.match(s, /could not check which program holds that port/, "and what failed is named");
  assert.doesNotMatch(s, /never served one/, "it must not deny a successor that answered");
  // NOT quit-and-reopen: this state is only reachable with a crew on the port the
  // launch targets, and it targets that port on purpose, so a plain reopen lands
  // on the crew-configured refusal and starts nothing.
  assert.match(s, /KIROCREW_PORT set to a port number that has no remote host/,
    "the route named is the one that actually starts a gateway here");
  assert.doesNotMatch(s, /open it again instead/, "a plain reopen does not recover here");
});

test("describeGatewayFailure: the unreadable probe outranks a stale failed attempt", () => {
  // Both flags can sit on one record: an earlier click lost its successor, a
  // later one reached the unreadable probe. The later outcome is the one to
  // report, and the supervisor clears the older flag as well -- this ordering
  // means a path that forgets to still cannot describe the wrong click.
  const s = describeGatewayFailure({
    disabled: true,
    port: 7778,
    remoteHost: "a.example.com",
    canStartHere: true,
    localStartFailed: true,
    localStartPortBusy: 5480,
    localStartUnverifiable: 5476,
  });
  assert.match(s, /could not check which program holds that port/);
  assert.doesNotMatch(s, /never served one/);
  assert.doesNotMatch(s, /5480/, "and the earlier busy port is not the story either");
});

// ── tailLines ──

test("tailLines returns the last n lines", () => {
  assert.strictEqual(tailLines("a\nb\nc\nd\ne", 2), "d\ne");
});

test("tailLines returns all lines when there are fewer than n", () => {
  assert.strictEqual(tailLines("x\ny", 10), "x\ny");
});

test("tailLines trims trailing blank lines", () => {
  assert.strictEqual(tailLines("a\nb\n\n\n", 2), "a\nb");
});

test("tailLines on empty/null input", () => {
  assert.strictEqual(tailLines("", 5), "");
  assert.strictEqual(tailLines(null, 5), "");
});

// ── isPortInUse ──

// What the gateway writes to the launch log when its port stays held, by holder
// kind (listener.py `_log_port_still_in_use`).
const GIVE_UP_KIRO_CREW_HOLDER = "15:40:17 ERROR kiro_crew.dashboard.server: Port 5476 still in use after 15s — another Kiro Crew gateway holds it.\n"
  + "Stop it with: kirocrew stop\n"
  + "Or start on another port: kirocrew gateway --port 5477  (or set KIROCREW_PORT=5477)";
const GIVE_UP_UNIDENTIFIED_HOLDER = "15:40:17 ERROR kiro_crew.dashboard.server: Port 5476 still in use after 15s — held by another program or another Kiro Crew gateway.\n"
  + "If it is a Kiro Crew gateway, stop it with: kirocrew stop\n"
  + "Otherwise, start on another port: kirocrew gateway --port 5477  (or set KIROCREW_PORT=5477)";
const GIVE_UP_OTHER_PROGRAM = "15:40:17 ERROR kiro_crew.dashboard.server: Port 5476 still in use after 15s — it is held by another program, not a Kiro Crew gateway.\n"
  + "Free it, or start on another port: kirocrew gateway --port 5477  (or set KIROCREW_PORT=5477)";

// A launch-log tail whose current attempt wrote `lines`.
const thisAttempt = (lines) => `${SPAWN_MARKER}\n${lines}`;

test("isPortInUse reads the gateway's give-up on a port a Kiro Crew gateway may hold", () => {
  assert.strictEqual(isPortInUse(thisAttempt(GIVE_UP_KIRO_CREW_HOLDER)), true);
  assert.strictEqual(isPortInUse(thisAttempt(GIVE_UP_UNIDENTIFIED_HOLDER)), true);
});

test("isPortInUse leaves another program's port, and the wait before a give-up, to the plain failure", () => {
  // Force-stop never stops a port holder it cannot identify as Kiro Crew.
  assert.strictEqual(isPortInUse(thisAttempt(GIVE_UP_OTHER_PROGRAM)), false);
  // The gateway may still bind after this notice.
  assert.strictEqual(
    isPortInUse(thisAttempt("15:40:02 WARNING kiro_crew.dashboard.server: Port 5476 in use — waiting up to 15s for the previous gateway to release it…")),
    false,
  );
});

test("isPortInUse detects an OS bind failure", () => {
  assert.strictEqual(isPortInUse("OSError: [Errno 48] Address already in use"), true);
  assert.strictEqual(isPortInUse("Error: listen EADDRINUSE: address already in use :::7788"), true);
});

test("isPortInUse is false for unrelated logs / empty input", () => {
  assert.strictEqual(isPortInUse("ModuleNotFoundError: No module named 'yaml'"), false);
  assert.strictEqual(isPortInUse("gateway child exited code=1 signal=null"), false);
  assert.strictEqual(isPortInUse(""), false);
  assert.strictEqual(isPortInUse(null), false);
});
// ── readLogTail: bounded tail read, not the whole file ──

function tmpLogFile(contents) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-launchlog-"));
  const file = path.join(dir, "gateway-launch.log");
  fs.writeFileSync(file, contents);
  return { dir, file };
}

test("readLogTail returns the same 60-line tail as a whole read for a small log", () => {
  const lines = Array.from({ length: 200 }, (_, i) => `line ${i}`);
  const { dir, file } = tmpLogFile(lines.join("\n") + "\n");
  try {
    const got = readLogTail(file, { fs, lines: 60 });
    assert.strictEqual(got, tailLines(lines.join("\n"), 60));
    assert.strictEqual(got.split("\n").length, 60);
    assert.strictEqual(got.split("\n")[0], "line 140");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
);

test("readLogTail reads only the file's tail for a log far over the byte cap", () => {
  // A file much larger than the 256 KiB cap: filler bytes, then the real tail.
  const filler = "x".repeat(2 * 1024 * 1024);
  const tail = Array.from({ length: 80 }, (_, i) => `entry ${i}`).join("\n") + "\n";
  const { dir, file } = tmpLogFile(filler + "\n" + tail);
  try {
    // A tiny maxBytes proves the read is positioned at the end, not the start:
    // with the whole-file bug the first line would be filler "xxxx...".
    const got = readLogTail(file, { fs, lines: 60, maxBytes: 4096 });
    const gotLines = got.split("\n");
    assert.strictEqual(gotLines.length, 60);
    assert.strictEqual(gotLines[gotLines.length - 1], "entry 79");
    assert.ok(!got.includes("x".repeat(100)), "tail read must not include head filler");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
);

test("readLogTail returns empty string when the file does not exist", () => {
  const missing = path.join(os.tmpdir(), "kc-no-such-launchlog-xyz.log");
  assert.strictEqual(readLogTail(missing, { fs, lines: 60 }), "");
}
);

// ── rotateLaunchLog: one-generation size-gated rotation ──

test("rotateLaunchLog renames the log aside when it is over the cap", () => {
  const { dir, file } = tmpLogFile("A".repeat(2048));
  try {
    const out = rotateLaunchLog(file, { fs, capBytes: 1024 });
    assert.strictEqual(out.rotated, true);
    const prev = path.join(dir, "gateway-launch.previous.log");
    assert.strictEqual(out.previousPath, prev);
    assert.strictEqual(fs.existsSync(file), false, "current log renamed away");
    assert.strictEqual(readSource(prev, "utf8"), "A".repeat(2048));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
);

test("rotateLaunchLog overwrites an existing previous generation (two files, not N)", () => {
  const { dir, file } = tmpLogFile("new".repeat(1024));
  const prev = path.join(dir, "gateway-launch.previous.log");
  fs.writeFileSync(prev, "stale previous generation");
  try {
    const out = rotateLaunchLog(file, { fs, capBytes: 1024 });
    assert.strictEqual(out.rotated, true);
    assert.strictEqual(readSource(prev, "utf8"), "new".repeat(1024));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
);

test("rotateLaunchLog leaves a log under the cap untouched", () => {
  const { dir, file } = tmpLogFile("short log\n");
  try {
    const out = rotateLaunchLog(file, { fs, capBytes: 10 * 1024 * 1024 });
    assert.strictEqual(out.rotated, false);
    assert.strictEqual(fs.existsSync(file), true);
    assert.strictEqual(readSource(file, "utf8"), "short log\n");
    assert.strictEqual(fs.existsSync(path.join(dir, "gateway-launch.previous.log")), false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
);

test("rotateLaunchLog is a no-op on first launch when the file does not exist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-launchlog-"));
  const file = path.join(dir, "gateway-launch.log");
  try {
    const out = rotateLaunchLog(file, { fs });
    assert.strictEqual(out.rotated, false);
    assert.strictEqual(out.previousPath, null);
    assert.strictEqual(fs.existsSync(file), false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}
);

// A long first launch counts toward a named deadline, and a timeout on the
// app's own live child names that child instead of asking for a new gateway.
test("the wait status names the deadline it counts toward", async () => {
  const { p, statuses } = harness({
    checkBackend: () => Promise.reject(new Error("not yet")),
    maxWaitMs: 30_000,
  });
  await assert.rejects(p, (e) => e.kind === "timeout" && e.waitedMs === 30_000);
  assert.strictEqual(statuses[0], "Waiting for gateway… 0s of 30s");
  assert.ok(statuses.includes("Waiting for gateway… 30s of 30s"));
});

test("a spawned gateway that never answered is not sent to 'kirocrew gateway'", () => {
  const msg = describeSpawnedGatewayTimeout(30_000);
  assert.match(msg, /started its gateway, but it did not answer within 30 seconds/);
  assert.match(msg, /Retry to keep waiting/);
  assert.doesNotMatch(msg, /kirocrew gateway/);
});

test("only a timeout on our own still-running child gets the not-answering dialog", () => {
  const live = { exitCode: null, signalCode: null };
  const base = { error: { kind: "timeout" }, ownTarget: true, ownership: "spawned", child: live };
  assert.strictEqual(isLiveSpawnedTimeout(base), true);
  assert.strictEqual(isLiveSpawnedTimeout({ ...base, error: { kind: "failed" } }), false);
  assert.strictEqual(isLiveSpawnedTimeout({ ...base, ownTarget: false }), false);
  for (const ownership of ["none", "reused-local", "reused-service"]) {
    assert.strictEqual(isLiveSpawnedTimeout({ ...base, ownership }), false, ownership);
  }
  assert.strictEqual(isLiveSpawnedTimeout({ ...base, child: null }), false);
  assert.strictEqual(isLiveSpawnedTimeout({ ...base, child: { exitCode: 1, signalCode: null } }), false);
  assert.strictEqual(isLiveSpawnedTimeout({ ...base, child: { exitCode: null, signalCode: "SIGKILL" } }), false);
  const supervisor = readSource(path.join(__dirname, "..", "gateway-supervisor.js"), "utf8");
  assert.match(supervisor, /isLiveSpawnedTimeout\(\{\s*error,\s*ownTarget: targetBackendUrl === BACKEND_URL,\s*ownership: gatewayOwnership,\s*child: gatewayProcess,\s*\}\)\) \{[\s\S]{0,400}message = describeSpawnedGatewayTimeout\(error\.waitedMs\)/);
});

// Readiness readings in order (the last one repeats), on the same fake clock as
// harness(): the timer advances the clock by the requested delay.
function startsHarness(readings) {
  let t = 0;
  const seen = [];
  const p = waitWhileGatewayStarts({
    readiness: async () => {
      const reading = readings.length > 1 ? readings.shift() : readings[0];
      seen.push(reading);
      return reading;
    },
    now: () => t,
    setTimeoutFn: (fn, ms) => { t += ms; queueMicrotask(fn); },
  });
  return { p, seen };
}

test("waitWhileGatewayStarts returns at once unless the gateway says it is starting", async () => {
  for (const reading of ["ready", "page-ready", "shutting-down", "unknown"]) {
    const { p, seen } = startsHarness([reading]);
    assert.deepStrictEqual(await p, { readiness: reading, waitedMs: 0 }, reading);
    assert.deepStrictEqual(seen, [reading]);
  }
});

test("waitWhileGatewayStarts polls a starting gateway until it is ready", async () => {
  const { p, seen } = startsHarness(["starting", "starting", "ready"]);
  assert.deepStrictEqual(await p, { readiness: "ready", waitedMs: 100 });
  assert.deepStrictEqual(seen, ["starting", "starting", "ready"]);
});

test("waitWhileGatewayStarts ends as soon as a page can show the saved chats", async () => {
  const { p, seen } = startsHarness(["starting", "page-ready", "ready"]);
  assert.deepStrictEqual(await p, { readiness: "page-ready", waitedMs: 50 });
  assert.deepStrictEqual(seen, ["starting", "page-ready"]);
});

test("waitWhileGatewayStarts stops at its deadline when the gateway stays starting", async () => {
  const { p, seen } = startsHarness(["starting"]);
  assert.deepStrictEqual(await p, { readiness: "starting", waitedMs: FIRST_LOAD_READY_WAIT_MS });
  assert.strictEqual(seen.length, FIRST_LOAD_READY_WAIT_MS / 50 + 1);
});

test("the launch waits for readiness only after an upgrade cache clear", () => {
  const main = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
  assert.match(main, /\.then\(async \(response\) => classifyFirstLoadReadiness\(response\.status,/);
  assert.match(
    main,
    /const cleared = await clearCacheOnUpgrade\(\{[\s\S]*?\n      \}\);\n      if \(!cleared\) return;\n      early\?\.abandon\("the page's caches were cleared"\);\n      const \{ readiness, waitedMs \} = await waitWhileGatewayStarts\(\{\n        readiness: \(\) => fetch\(BACKEND_URL \+ "\/api\/ready"/,
  );
});
