"use strict";

// A gateway answers /api/live before it publishes the credential the local mint
// reads. The connect that follows its first answer looks for it for as long as
// our own child is starting, so a fast poll does not load a signed-out dashboard.

const { EventEmitter } = require("node:events");
const path = require("node:path");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { showLoadingThenConnect } = require("../runtime/gateway/connect-flow");
const { createTokenSources } = require("../runtime/gateway/token-sources");
const { loadDashboardWithToken } = require("../token-retry");
const { flush } = require("./gateway-supervisor-test-helpers");

const PORT = 5476;
const BACKEND = `http://localhost:${PORT}`;
const OWN_PID = 1234;
const LIVE = "live-secret";
const DEAD = "dead-secret";

/**
 * Token sources over a gateway that publishes LIVE after `publishAfter` pauses
 * (Infinity: never), is done starting after `startedAfter` of them, and accepts
 * only `accepts`. `leftover` is what a crashed gateway left on disk until then.
 */
function sources({
  publishAfter = 0, startedAfter = Infinity, accepts = LIVE, leftover = "",
  published = (pauses) => pauses >= publishAfter,
  child = { pid: OWN_PID, exitCode: null }, remoteHosts, onPause = () => {}, onReading = () => {},
} = {}) {
  const seen = { pauses: [], proofs: [], secrets: [], readings: 0 };
  const built = createTokenSources({
    store: { get: (key) => (key === "remoteHosts" ? remoteHosts : undefined) },
    port: PORT,
    backendUrl: BACKEND,
    execFile() { throw new Error("no ssh in this test"); },
    fs: {
      readFileSync() {
        if (published(seen.pauses.length)) return `${LIVE}\n`;
        if (leftover) return `${leftover}\n`;
        throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
      },
    },
    path,
    http: {
      get(_url, options, onResponse) {
        const secret = options.headers["X-Local-Secret"];
        seen.secrets.push(secret);
        const response = Object.assign(new EventEmitter(), { statusCode: secret === accepts ? 200 : 403, resume() {} });
        queueMicrotask(() => {
          onResponse(response);
          response.emit("data", '{"token":"minted"}');
          response.emit("end");
        });
        return new EventEmitter();
      },
    },
    isWindows: false,
    log: () => {},
    sendStatus: () => {},
    mintPortPids: async (port, ownPid) => { seen.proofs.push([port, ownPid]); return [OWN_PID]; },
    getGatewayProcess: () => child,
    psPpid: async () => "",
    holdsHomeGatewayLock: async () => false,
    gatewayStarting: async () => { seen.readings += 1; onReading(); return seen.pauses.length < startedAfter; },
    setTimeoutFn: (fn, ms) => { seen.pauses.push(ms); onPause(seen.pauses.length); setImmediate(fn); },
  });
  return { mint: built.mintLocalTokenAtBoot, seen };
}

test("a credential published after the first answer is looked for, then sent", async () => {
  const { mint, seen } = sources({ publishAfter: 3 });
  assert.equal(await mint(), "minted");
  assert.deepEqual(seen.pauses, [25, 25, 25]);
  assert.deepEqual(seen.proofs, [[PORT, OWN_PID]], "the listener is proven once there is something to send");
  assert.deepEqual(seen.secrets, [LIVE]);
});

test("a credential already on disk mints without a pause or a question", async () => {
  const { mint, seen } = sources();
  assert.equal(await mint(), "minted");
  assert.deepEqual(seen.pauses, []);
  assert.equal(seen.readings, 0);
});

test("a crashed gateway's credential is sent once, and the live one when it appears", async () => {
  const { mint, seen } = sources({ leftover: DEAD, publishAfter: 4 });
  assert.equal(await mint(), "minted");
  assert.deepEqual(seen.pauses, [25, 25, 25, 25]);
  assert.deepEqual(seen.secrets, [DEAD, LIVE]);
  assert.deepEqual(seen.proofs, Array(2).fill([PORT, OWN_PID]), "every attempt proves the listener again");
});

test("a gateway done starting gets one last attempt, and no pause after it", async () => {
  const { mint, seen } = sources({ publishAfter: Infinity, startedAfter: 2 });
  assert.equal(await mint(), "");
  assert.deepEqual(seen.pauses, [25, 25]);
  assert.equal(seen.proofs.length, 1);
});

test("a credential published as the start ends is sent by the last attempt", async () => {
  // The files appear between the look and the reading that says it is over.
  let published = false;
  const { mint, seen } = sources({
    startedAfter: 0, published: () => published, onReading: () => { published = true; },
  });
  assert.equal(await mint(), "minted");
  assert.deepEqual(seen.pauses, []);
  assert.deepEqual(seen.secrets, [LIVE]);
});

test("a gateway that keeps starting is looked at for one second at most", async () => {
  const { mint, seen } = sources({ publishAfter: Infinity });
  assert.equal(await mint(), "");
  assert.equal(seen.pauses.reduce((sum, ms) => sum + ms, 0), 1000);
});

test("time in which the gateway is too busy to answer does not use up the second", async (t) => {
  // Its first reading takes 1.5 s of clock time; it publishes one pause later.
  let clock = 0;
  t.mock.method(performance, "now", () => clock);
  t.mock.method(Date, "now", () => clock);
  const { mint, seen } = sources({ publishAfter: 2, onReading: () => { if (clock === 0) clock = 1500; } });
  assert.equal(await mint(), "minted");
  assert.deepEqual(seen.pauses, [25, 25]);
});

test("a first launch signs in when its hook outlasts the second and the credential comes late", { timeout: 10_000 }, async (t) => {
  // The hook waits for /api/ready, which can take 15 s; the gateway publishes
  // while it waits, long after a second of looking would have ended.
  let published = false;
  const { mint, seen } = sources({ published: () => published });
  t.mock.method(performance, "now", () => seen.pauses.reduce((sum, ms) => sum + ms, 0));
  let hookOver;
  const loads = [];
  const window = {
    isDestroyed: () => false,
    webContents: Object.assign(new EventEmitter(), {
      isDestroyed: () => false,
      async loadURL(url) { loads.push(`load ${url}`); },
      session: { fetch: async (url) => { loads.push(`exchange ${url}`); return { arrayBuffer: async () => {} }; } },
    }),
  };
  const connecting = showLoadingThenConnect({
    BACKEND_URL: BACKEND,
    glog() {},
    http: {
      get(_url, onResponse) {
        queueMicrotask(() => onResponse({ statusCode: 200, resume() {} }));
        return new EventEmitter();
      },
    },
    paintLoadingScreen: async () => {},
    revealWindowForConnect() {},
    waitForBackend: async () => {},
    mintLocalTokenAtBoot: mint,
    fetchRemoteToken: async () => ({ token: "" }),
    defaultedPort: () => String(PORT),
    fadeLoadingScreen: async () => {},
    loadDashboardWithToken,
    dashboardEntryUrl: (url) => `${url}/`,
    mainWindow: () => window,
    startLivenessMonitor() {},
  }, window, BACKEND, { beforeNavigate: () => new Promise((resolve) => { hookOver = resolve; }) });
  // Enough turns for a full second of 25 ms pauses.
  for (let i = 0; i < 200; i += 1) await flush();
  published = true;
  hookOver();
  await connecting;
  assert.deepEqual(loads, [`exchange ${BACKEND}/?token=minted`, `load ${BACKEND}/`]);
});

test("a child that exits ends the looking", async () => {
  const child = { pid: OWN_PID, exitCode: null };
  const { mint, seen } = sources({
    publishAfter: Infinity, child, onPause: (count) => { if (count === 2) child.exitCode = 1; },
  });
  assert.equal(await mint(), "");
  assert.deepEqual(seen.pauses, [25, 25]);
  assert.deepEqual(seen.proofs, []);
});

for (const [name, options, url] of [
  ["a gateway this app did not start", { child: null }, BACKEND],
  ["a connection window's gateway", {}, "http://localhost:5999"],
  ["a port a remote crew is configured on", { remoteHosts: { [PORT]: { host: "devbox.example.com" } } }, BACKEND],
]) {
  test(`${name} is refused at once, with a credential on disk or not`, async () => {
    const { mint, seen } = sources(options);
    assert.equal(await mint(url), "");
    assert.deepEqual(seen, { pauses: [], proofs: [], secrets: [], readings: 0 });
  });
}
