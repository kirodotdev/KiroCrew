"use strict";

// The stop goes out with the session the shell keeps for the preview read, so a press of the
// shortcut waits for no token. The cookie goes only to the live listener of this app's gateway.
// A stop that was refused follows the minted way of before in the same call, and no other stop
// is sent twice: the gateway takes a second for the person's second press.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { BOUNDED, harness } = require("./desktop-agent-test-helpers");
const { ENABLED_KEY, HOTKEY_KEY } = require("../runtime/desktop-agent/index");
const { SUGGESTED_HOTKEY } = require("../runtime/desktop-agent/hotkey");
const { createTokenSources } = require("../runtime/gateway/token-sources");
const { createRunStopper, STATE_PATH, STOP_PATH } = require("../runtime/desktop-agent/run-stop");

const URL_ = "http://127.0.0.1:7788";
const COOKIE = "mc_token_7788=s3ss10n";
const STOPPED = { run: { state: "stopped" } };
const RUNNING = { run: { state: "running" } };

const answer = (status, body) => ({
  ok: status === 200, status, json: async () => body,
  headers: { getSetCookie: () => [`${COOKIE}; Path=/; HttpOnly`] },
});

/** A stopper that is signed in, and what it sent since. *withSession* answers a request that
 *  carries the cookie, *withToken* one that carries a minted token. */
async function signedIn({ withSession = () => answer(200, STOPPED), withToken = () => answer(200, STOPPED), holds = () => true, ...more } = {}) {
  const state = { sent: [], mints: 0, lines: [], holds: () => true };
  const stopper = createRunStopper({
    backendUrl: URL_,
    mintLocalToken: async () => { state.mints += 1; return `minted-${state.mints}`; },
    holdsListener: (url) => state.holds(url),
    log: (line) => state.lines.push(line),
    fetchFn: async (target, init) => {
      const url = new URL(target);
      const cookie = init.headers?.Cookie;
      state.sent.push(`${init.method} ${url.pathname}${cookie ? " cookie" : ""}${url.searchParams.has("token") ? " token" : ""}`);
      assert.equal(url.origin, URL_);
      assert.ok(init.signal instanceof AbortSignal);
      assert.equal(init.headers?.Origin, undefined, "the gateway judges it as a program of this machine");
      if (state.ready !== true) return answer(200, { preview: true, ...RUNNING });
      if (cookie) assert.equal(cookie, COOKIE);
      return cookie ? withSession(init, url) : withToken(init, url);
    },
    ...more,
  });
  assert.equal(await stopper.previewOn(), true);
  Object.assign(state, { ready: true, sent: [], mints: 0, holds });
  return { stopper, state };
}

test("a stop uses the kept session and mints nothing", BOUNDED, async () => {
  const { stopper, state } = await signedIn();
  assert.equal(await stopper.stop(), true);
  assert.deepEqual(state.sent, [`POST ${STOP_PATH} cookie`]);
  assert.equal(state.mints, 0);
});

test("a refused session falls back to a minted token in the same call, and is not sent again", BOUNDED, async () => {
  for (const status of [401, 403]) {
    const { stopper, state } = await signedIn({ withSession: () => answer(status, {}) });
    assert.equal(await stopper.stop(), true, String(status));
    assert.deepEqual(state.sent, [`POST ${STOP_PATH} cookie`, `POST ${STOP_PATH} token`], String(status));
    assert.equal(await stopper.stop(), true);
    assert.deepEqual(state.sent.slice(2), [`POST ${STOP_PATH} token`], String(status));
  }
});

test("a lost listener gets no cookie, and neither does one that cannot be checked", BOUNDED, async () => {
  for (const holds of [() => false, () => { throw new Error("unreadable"); }]) {
    const { stopper, state } = await signedIn({ holds });
    assert.equal(await stopper.stop(), true);
    assert.deepEqual(state.sent, [`POST ${STOP_PATH} token`]);
  }
});

test("with no session, or after a sign-out, the stop mints its own token", BOUNDED, async () => {
  const { stopper, state } = await signedIn();
  stopper.signOut();
  assert.equal(await stopper.stop(), true);
  assert.deepEqual(state.sent, [`POST ${STOP_PATH} token`]);
});

test("a stop with no answer, or any answer but a refusal, is sent once, and one read of the state follows", BOUNDED, async () => {
  const lost = () => { throw new TypeError("fetch failed"); };
  const slow = (init) => new Promise((_resolve, reject) => {
    init.signal.addEventListener("abort", () => reject(new DOMException("timed out", "TimeoutError")));
  });
  const cut = () => ({ ...answer(200), json: async () => { throw new TypeError("terminated"); } });
  for (const [name, withSession] of Object.entries({ lost, slow, cut, "an error": () => answer(500, {}), "not found": () => answer(404, {}) })) {
    for (const [state, stopped] of [[STOPPED, true], [RUNNING, false]]) {
      const { stopper, state: seen } = await signedIn({ withSession, timeoutMs: 30, withToken: () => answer(200, state) });
      assert.equal(await stopper.stop(), stopped, name);
      assert.deepEqual(seen.sent, [`POST ${STOP_PATH} cookie`, `GET ${STATE_PATH} token`], name);
    }
  }
});

test("a session given up while a stop is out does not send it again", BOUNDED, async () => {
  let shell = null;
  const { stopper, state } = await signedIn({ withSession: () => { shell.signOut(); throw new TypeError("fetch failed"); } });
  shell = stopper;
  assert.equal(await stopper.stop(), true);
  assert.deepEqual(state.sent, [`POST ${STOP_PATH} cookie`, `GET ${STATE_PATH} token`]);
});

/** The shell with a run going and a kept session, and the mint's own question about the
 *  listener (token-sources.js) over a child and a port the test changes. */
async function liveShell() {
  const gateway = { child: { pid: 1234, exitCode: null }, holders: [1234] };
  const sources = createTokenSources({
    store: { get: () => undefined }, port: 7788, backendUrl: "http://127.0.0.1:7788", path: require("node:path"),
    fs: { constants: {}, existsSync: () => true, readFileSync: () => "left behind" },
    execFile: () => {}, http: {}, isWindows: false, log: () => {}, sendStatus: () => {},
    mintPortPids: async () => gateway.holders, getGatewayProcess: () => gateway.child,
    psPpid: async () => "", holdsHomeGatewayLock: async () => false,
  });
  const h = harness({
    storeValues: { [ENABLED_KEY]: true, [HOTKEY_KEY]: SUGGESTED_HOTKEY }, preview: null, listener: sources.ownsLocalListener,
    // The files stay on disk whatever becomes of the gateway.
    holdsListener: () => true,
  });
  h.gateway.hold();
  const refreshed = h.agent.refresh();
  (await h.gateway.next()).respond({ body: { preview: true, ...RUNNING } });
  await refreshed;
  h.agent.ask();
  const wc = h.panel().webContents;
  await wc.loaded;
  wc.emit("did-finish-load");
  assert.equal(await h.invoke("desktop-agent:state", wc, { live: true }), true);
  const press = async () => {
    const before = h.gateway.calls.length;
    h.agent.trayItems().find((item) => item.label === "Stop").click();
    const call = await h.gateway.next();
    call.respond({ body: STOPPED });
    await h.agent.whenStopSettled();
    assert.equal(h.gateway.calls.length, before + 1);
    return { method: call.method, cookie: call.cookie, token: call.url.searchParams.has("token") };
  };
  return { gateway, press };
}

test("the shell sends the cookie to its own live gateway only, whatever files are left", BOUNDED, async () => {
  const own = await liveShell();
  assert.deepEqual(await own.press(), { method: "POST", cookie: "mc_token_7788=session-1", token: false });
  for (const [name, change] of [
    ["its gateway died", (gateway) => { gateway.child.exitCode = 1; gateway.holders = [99]; }],
    ["no child", (gateway) => { gateway.child = null; }],
    ["another process took the port", (gateway) => { gateway.holders = [99]; }],
    ["the port cannot be read", (gateway) => { gateway.holders = null; }],
  ]) {
    const { gateway, press } = await liveShell();
    change(gateway);
    // The stand-in mint gives a token here; the real one refuses for the same reasons.
    assert.deepEqual(await press(), { method: "POST", cookie: "", token: true }, name);
  }
});

test("a stop tried again reads the state with the session, and a run that ended gets no stop", BOUNDED, async () => {
  const { stopper, state } = await signedIn();
  assert.equal(await stopper.stop({ mayHaveEnded: true }), true);
  assert.deepEqual(state.sent, [`GET ${STATE_PATH} cookie`]);
  const going = await signedIn({ withSession: (init) => answer(200, init.method === "POST" ? STOPPED : RUNNING) });
  assert.equal(await going.stopper.stop({ mayHaveEnded: true }), true);
  assert.deepEqual(going.state.sent, [`GET ${STATE_PATH} cookie`, `POST ${STOP_PATH} cookie`]);
});

test("nothing rejects and nothing logs a token or the cookie, whatever fails", BOUNDED, async () => {
  const fail = () => { throw new Error(`${COOKIE} ?token=minted-1`); };
  const { stopper, state } = await signedIn({ withSession: fail, withToken: fail });
  assert.equal(await stopper.stop(), false);
  assert.ok(state.lines.length > 0);
  assert.equal(state.lines.some((line) => line.includes("minted-") || line.includes("s3ss10n")), false);
});
