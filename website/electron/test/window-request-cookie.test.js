"use strict";

// #58167: the dashboard window's own requests carry Chromium's cookie for
// `localhost:<port>`. While another process holds `[::1]:<port>` the gateway
// binds only 127.0.0.1 and records that in run/gateway-<port>.login-host, so a
// `localhost` request can reach the other process. The window's request
// handler must then send no Cookie, on page loads and on the WebSocket alike,
// and must keep it everywhere else.
const { describe, it, before, after } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const net = require("net");
const os = require("os");
const path = require("path");

const { dashboardRequestHeaders } = require("../window-lifecycle");
const { setSharedPortCheck } = require("../gateway-session-token");
const { createTokenSources } = require("../runtime/gateway/token-sources");

const COOKIE = "mc_token_PORT=secret";

// The real check main.js installs, over a real data home on disk.
function gatewayCheck() {
  return createTokenSources({
    store: { get: () => undefined },
    port: 0,
    backendUrl: "http://localhost:0",
    execFile: () => { throw new Error("no command expected"); },
    fs,
    path,
    http: { get() { throw new Error("no request expected"); } },
    isWindows: process.platform === "win32",
    log: () => {},
    sendStatus: () => {},
    mintPortPids: async () => null,
    getGatewayProcess: () => null,
    psPpid: async () => "",
    holdsHomeGatewayLock: async () => false,
  }).loopbackNameUncovered;
}

function cookieSent(url, headerName = "Cookie") {
  const headers = dashboardRequestHeaders({
    url,
    resourceType: "mainFrame",
    requestHeaders: { [headerName]: COOKIE, Accept: "*/*" },
  });
  assert.equal(headers.Accept, "*/*", "other headers are kept");
  return Object.keys(headers).some((name) => name.toLowerCase() === "cookie");
}

describe("dashboard window cookie while [::1] is held by another process", () => {
  let home;
  let foreign;
  let port;
  const savedHome = process.env.KIROCREW_HOME;

  before(async () => {
    home = fs.mkdtempSync(path.join(os.tmpdir(), "window-cookie-"));
    fs.mkdirSync(path.join(home, "run"));
    process.env.KIROCREW_HOME = home;
    setSharedPortCheck(gatewayCheck());
    // A foreign holder of [::1]:<port>. A host with no IPv6 loopback still
    // runs every case: the decision reads only the gateway's record.
    foreign = net.createServer();
    port = await new Promise((resolve) => {
      foreign.once("error", () => { foreign = null; resolve(54876); });
      foreign.listen(0, "::1", () => resolve(foreign.address().port));
    });
  });

  after(() => {
    foreign?.close();
    setSharedPortCheck(null);
    if (savedHome === undefined) delete process.env.KIROCREW_HOME;
    else process.env.KIROCREW_HOME = savedHome;
    fs.rmSync(home, { recursive: true, force: true });
  });

  const record = () => path.join(home, "run", `gateway-${port}.login-host`);

  it("sends no Cookie to localhost on http or ws while the record names 127.0.0.1", () => {
    fs.writeFileSync(record(), "127.0.0.1\n", "utf8");
    try {
      assert.equal(cookieSent(`http://localhost:${port}/`), false, "page load");
      assert.equal(cookieSent(`http://localhost:${port}/api/sessions?x=1`), false, "fetch");
      assert.equal(cookieSent(`ws://localhost:${port}/ws`), false, "WebSocket");
      assert.equal(cookieSent(`ws://localhost:${port}/ws`, "cookie"), false, "lower-case header name");
    } finally {
      fs.rmSync(record(), { force: true });
    }
  });

  it("keeps the Cookie for our own gateway: no record, or a literal loopback URL", () => {
    assert.equal(cookieSent(`http://localhost:${port}/`), true, "no record");
    assert.equal(cookieSent(`ws://localhost:${port}/ws`), true, "no record, WebSocket");
    fs.writeFileSync(record(), "127.0.0.1\n", "utf8");
    try {
      assert.equal(cookieSent(`http://127.0.0.1:${port}/`), true, "127.0.0.1 literal");
      assert.equal(cookieSent(`ws://127.0.0.1:${port}/ws`), true, "127.0.0.1 literal, WebSocket");
      assert.equal(cookieSent(`http://[::1]:${port}/`), true, "[::1] literal");
      assert.equal(cookieSent(`http://localhost:${port + 1}/`), true, "another port");
    } finally {
      fs.rmSync(record(), { force: true });
    }
  });

  it("keeps the Cookie on a request with no parsable URL", () => {
    assert.equal(cookieSent(undefined), true);
    assert.equal(cookieSent("not a url"), true);
  });
});
