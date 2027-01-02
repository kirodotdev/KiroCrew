// An update on quit starts two stops: main.js's quit listener and the update
// lane's stop before the install. The second must join the first, not post
// /api/shutdown again.
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");

const { createShutdown } = require("../runtime/gateway/shutdown");
const { listenerSecretPath } = require("../local-token");

// A child that ignores SIGTERM, so only the server's SIGKILL on a received
// /api/shutdown stops it. Resolves once its handler is registered.
async function spawnGateway() {
  const child = spawn(process.execPath, [
    "-e", "process.on('SIGTERM',()=>{}); console.log('ready'); setInterval(()=>{}, 1e9);",
  ]);
  await new Promise((resolve) => {
    let buf = "";
    child.stdout.on("data", (d) => { buf += d; if (buf.includes("ready")) resolve(); });
  });
  return child;
}

async function setup(t) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "kc-stop-join-"));
  const previous = process.env.KIROCREW_HOME;
  process.env.KIROCREW_HOME = home;
  let child = await spawnGateway();
  const requests = [];
  const server = http.createServer((req, res) => {
    let body = "";
    req.on("data", (d) => { body += d; });
    req.on("end", () => {
      requests.push(body);
      res.writeHead(200);
      res.end('{"ok":true}');
      child?.kill("SIGKILL");
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;
  const entry = listenerSecretPath(home, String(port), "127.0.0.1", path);
  fs.mkdirSync(path.dirname(entry), { recursive: true });
  fs.writeFileSync(entry, "listener");
  t.after(() => {
    child?.kill("SIGKILL");
    server.close();
    if (previous === undefined) delete process.env.KIROCREW_HOME;
    else process.env.KIROCREW_HOME = previous;
    fs.rmSync(home, { recursive: true, force: true });
  });
  const lines = [];
  const shutdown = createShutdown({
    fs,
    path,
    http,
    processObj: process,
    port,
    backendUrl: `http://127.0.0.1:${port}`,
    isWindows: false,
    log: (line) => lines.push(line),
    setTimeoutFn: setTimeout,
    getGatewayProcess: () => child,
    setGatewayProcess: (value) => { child = value; },
    setSpawnedExecutablePaths: () => {},
    getRunLocalGateway: () => true,
    getGatewayOwnership: () => "spawned",
  });
  const stopLines = () => lines.filter((line) => line === "Stopping gateway gracefully...").length;
  return { home, requests, shutdown, stopLines, getChild: () => child };
}

test("the update lane's stop joins the quit's stop already running", async (t) => {
  const { requests, shutdown, stopLines, getChild } = await setup(t);
  const child = getChild();

  const onQuit = shutdown.stopGatewayGracefully({ restart: true });
  const forUpdate = shutdown.stopGatewayForUpdate({ restart: true });
  await Promise.all([onQuit, forUpdate]);

  assert.deepStrictEqual(requests, ['{"restart":true}'], "one /api/shutdown for one quit");
  assert.strictEqual(stopLines(), 1);
  assert.notStrictEqual(child.exitCode === null && child.signalCode === null, true, "the gateway is gone once both resolve");
  assert.strictEqual(getChild(), null);

  // Once settled, a later stop is a stop of its own: the child is gone, so it
  // sends nothing.
  await shutdown.stopGatewayGracefully();
  assert.strictEqual(requests.length, 1);
  assert.strictEqual(stopLines(), 1);
});

test("a Quit that joins a running stop still leaves its user-stop mark", async (t) => {
  const { home, requests, shutdown } = await setup(t);
  const mark = path.join(home, "kept-grants", "user-stop");

  const running = shutdown.stopGatewayGracefully();
  const quit = shutdown.stopGatewayGracefully({ userStop: true });
  await Promise.all([running, quit]);

  assert.deepStrictEqual(requests, [""], "the joining Quit sends no request of its own");
  assert.strictEqual(fs.existsSync(mark), true, "the next boot still ends the kept grants");
});

test("a relaunch that joins a plain stop still tells the gateway it restarts", async (t) => {
  const { requests, shutdown, stopLines } = await setup(t);

  const running = shutdown.stopGatewayGracefully();
  const relaunch = shutdown.stopGatewayGracefully({ restart: true });
  await Promise.all([running, relaunch]);

  assert.ok(requests.includes('{"restart":true}'), "the restart flag reaches the gateway");
  assert.ok(requests.length <= 2);
  assert.strictEqual(stopLines(), 1);
});

test("a stop says when the gateway accepted it, before the gateway is gone", async (t) => {
  const { shutdown, getChild } = await setup(t);
  const child = getChild();
  const seen = [];
  await shutdown.stopGatewayGracefully({ onAccepted: () => seen.push(child.signalCode) });
  assert.deepStrictEqual(seen, [null], "once, while the gateway still ran");
  assert.strictEqual(child.signalCode, "SIGKILL");
});
