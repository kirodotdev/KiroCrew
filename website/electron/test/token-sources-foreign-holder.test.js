"use strict";

// When the gateway could not hold its second loopback family because another
// process holds that address, it records the literal it does hold in
// run/gateway-<port>.login-host. `localhost` can then reach the other holder,
// which an unprivileged pid probe may not even list, so the shell must not
// treat a `localhost` origin on that port as its own gateway's.
const { test } = require("node:test");
const assert = require("node:assert");
const path = require("path");
const { createTokenSources } = require("../runtime/gateway/token-sources");

const OWN_PID = 1234;
const PORT = 5476;
const LOCALHOST_URL = `http://localhost:${PORT}`;
const LOGIN_HOST_FILE = `gateway-${PORT}.login-host`;

function sources({
  loginHost = null, backendUrl = LOCALHOST_URL, readError = null, onPids = () => {},
} = {}) {
  const reads = [];
  const box = { loginHost };
  const child = { pid: OWN_PID, exitCode: null };
  const built = createTokenSources({
    store: { get: () => undefined },
    port: PORT,
    backendUrl,
    execFile(file, _args, _options, callback) {
      callback(new Error(`unexpected command: ${file}`));
    },
    fs: {
      readFileSync(file) {
        reads.push(file);
        if (readError) throw Object.assign(new Error(readError), { code: readError });
        if (path.basename(file) === LOGIN_HOST_FILE && path.basename(path.dirname(file)) === "run"
          && box.loginHost !== null) {
          return box.loginHost;
        }
        const error = new Error(`ENOENT: ${file}`);
        error.code = "ENOENT";
        throw error;
      },
    },
    path,
    http: { get() { throw new Error("no request expected"); } },
    isWindows: false,
    log: () => {},
    sendStatus: () => {},
    mintPortPids: async () => { onPids(box); return [OWN_PID]; },
    getGatewayProcess: () => child,
    psPpid: async () => "",
    holdsHomeGatewayLock: async () => false,
  });
  return { ...built, reads };
}

test("ownsLocalListener: our gateway with no unheld-family record is ours", async () => {
  const built = sources();
  assert.strictEqual(built.loopbackNameUncovered(LOCALHOST_URL), false);
  assert.strictEqual(await built.ownsLocalListener(), true);
});

for (const held of ["127.0.0.1\n", "::1\n"]) {
  test(`ownsLocalListener: a gateway that holds only ${held.trim()} is not ours for localhost`, async () => {
    const built = sources({ loginHost: held });
    assert.strictEqual(built.loopbackNameUncovered(LOCALHOST_URL), true);
    assert.strictEqual(await built.ownsLocalListener(), false);
  });
}

test("loopbackNameUncovered: a literal URL dials one family, so the record does not apply", () => {
  const built = sources({ loginHost: "127.0.0.1\n" });
  assert.strictEqual(built.loopbackNameUncovered(`http://127.0.0.1:${PORT}`), false);
  assert.strictEqual(built.loopbackNameUncovered(`http://[::1]:${PORT}`), false);
});

test("loopbackNameUncovered: a record that names no loopback literal is ignored", () => {
  const built = sources({ loginHost: "example.com\n" });
  assert.strictEqual(built.loopbackNameUncovered(LOCALHOST_URL), false);
});

test("loopbackNameUncovered: reads the record of the URL's own port", () => {
  const built = sources({ loginHost: "127.0.0.1\n" });
  assert.strictEqual(built.loopbackNameUncovered("http://localhost:7777"), false);
  assert.ok(built.reads.some((file) => path.basename(file) === "gateway-7777.login-host"));
});

for (const code of ["EACCES", "EBUSY"]) {
  test(`loopbackNameUncovered: a record that cannot be read (${code}) counts as shared`, async () => {
    const built = sources({ readError: code });
    assert.strictEqual(built.loopbackNameUncovered(LOCALHOST_URL), true);
    assert.strictEqual(await built.ownsLocalListener(), false);
  });
}

test("ownsLocalListener: a listener lost while the pids are read is not ours", async () => {
  const built = sources({ onPids: (box) => { box.loginHost = "127.0.0.1\n"; } });
  assert.strictEqual(await built.ownsLocalListener(), false);
});
