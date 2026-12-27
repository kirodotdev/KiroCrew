"use strict";

// The gateway's unix socket, on a real socket and a real TCP listener in a temp dir.

const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { once } = require("node:events");
const { test } = require("node:test");
const assert = require("node:assert/strict");

const { gatewayFetch, gatewaySocketPath } = require("../gateway-socket");
const { askGatewayIdle } = require("../gateway-stop");

const LINUX = { skip: process.platform !== "linux" };

// Answers each request with the transport it arrived on.
async function serve(t, where, transport, code = "") {
  const server = http.createServer((req, res) => {
    server.calls = (server.calls || 0) + 1;
    req.resume();
    req.on("end", () => {
      res.statusCode = code ? 403 : 200;
      res.setHeader("Content-Type", "application/json");
      res.end(JSON.stringify({ code, transport, host: req.headers.host, idle: false, turns: transport === "socket" ? 1 : 2 }));
    });
  });
  server.listen(where);
  await once(server, "listening");
  t.after(() => server.close());
  return server;
}

async function gateway(t, { socket, code, tcpCode }) {
  // Not os.tmpdir(): a socket path has a length limit, and that root can be long.
  const home = fs.mkdtempSync("/tmp/gws-");
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  const tcp = await serve(t, { host: "127.0.0.1", port: 0 }, "tcp", tcpCode);
  const { port } = tcp.address();
  const file = path.join(home, `dashboard-${port}.sock`);
  if (socket === "live") await serve(t, { path: file }, "socket");
  if (code) await serve(t, { path: file }, "socket", code);
  if (socket === "stale") {
    // Left behind: bound under another name, so closing it does not remove this one.
    const dead = await serve(t, { path: `${file}.x` }, "dead");
    fs.renameSync(`${file}.x`, file);
    dead.close();
    await once(dead, "close");
  }
  fs.mkdirSync(path.join(home, "run"));
  fs.writeFileSync(path.join(home, "run", `gateway-${port}-127.0.0.1.secret`), "s");
  return { home, tcp, url: `http://127.0.0.1:${port}` };
}

const INIT = { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" };

for (const [socket, transport] of [["live", "socket"], ["stale", "tcp"], ["none", "tcp"]]) {
  test(`a ${socket} gateway socket is answered over ${transport}`, LINUX, async (t) => {
    const { home, url } = await gateway(t, { socket });
    const answer = await gatewayFetch(`${url}/api/x`, INIT, { home });
    assert.equal(answer.status, 200);
    const body = await answer.json();
    assert.equal(body.transport, transport);
    assert.equal(body.host, new URL(url).host);
    const idle = await askGatewayIdle({ backendUrl: url, kirocrewHome: home });
    assert.deepEqual(idle, { state: "busy", turns: transport === "socket" ? 1 : 2, background: 0 });
  });
}

test("a request an older gateway refuses on its socket is asked over TCP", LINUX, async (t) => {
  const { home, url } = await gateway(t, { code: "internal_secret_required" });
  const answer = await gatewayFetch(`${url}/api/x`, INIT, { home });
  assert.equal(answer.status, 200);
  assert.equal((await answer.json()).transport, "tcp");
});

test("it is asked over TCP once, whatever TCP answers", LINUX, async (t) => {
  const code = "internal_secret_required";
  const { home, url, tcp } = await gateway(t, { code, tcpCode: code });
  const answer = await gatewayFetch(`${url}/api/x`, INIT, { home });
  assert.equal(answer.status, 403);
  assert.equal((await answer.json()).transport, "tcp");
  assert.equal(tcp.calls, 1);
});

test("any other refusal on the socket is the answer", LINUX, async (t) => {
  const { home, url, tcp } = await gateway(t, { code: "session_required" });
  const answer = await gatewayFetch(`${url}/api/x`, INIT, { home });
  assert.equal(answer.status, 403);
  assert.equal((await answer.json()).code, "session_required");
  assert.equal(tcp.calls, undefined);
});

for (const [what, make] of [
  ["a file", (file) => fs.writeFileSync(file, "")],
  ["a directory", (file) => fs.mkdirSync(file)],
  ["a broken link", (file) => fs.symlinkSync(`${file}.gone`, file)],
]) {
  test(`${what} at the socket's path is answered over tcp`, LINUX, async (t) => {
    const { home, url } = await gateway(t, {});
    make(path.join(home, `dashboard-${new URL(url).port}.sock`));
    const answer = await gatewayFetch(`${url}/api/x`, INIT, { home });
    assert.equal((await answer.json()).transport, "tcp");
  });
}

test("only a local gateway on Linux has a socket path", () => {
  const fsMod = { statSync: () => ({ isSocket: () => true }) };
  const at = (backendUrl, platform = "linux", home = "/h") =>
    gatewaySocketPath({ backendUrl, home, platform, fsMod, pathMod: path.posix });
  assert.equal(at("http://127.0.0.1:5476"), "/h/dashboard-5476.sock");
  assert.equal(at("http://203.0.113.7:5476"), "");
  assert.equal(at("http://127.0.0.1:5476", "darwin"), "");
  assert.equal(at("http://127.0.0.1:5476", "win32"), "");
  assert.equal(at("http://127.0.0.1:5476", "linux", ""), "");
});
