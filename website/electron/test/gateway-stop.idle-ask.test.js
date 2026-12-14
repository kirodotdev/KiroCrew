"use strict";

// askGatewayIdle: the shell's POST /api/restart/when-idle. Every case runs on
// an in-memory http module and secret files; nothing touches the network, the
// disk or a real timer.

const path = require("node:path");
const { EventEmitter } = require("node:events");
const { test } = require("node:test");
const assert = require("node:assert");

const { askGatewayCronJobs, askGatewayIdle } = require("../gateway-stop");

const HOME = "/virtual/kirocrew-home";
const URL_V4 = "http://127.0.0.1:5476";

// The gateway publishes one secret per bound address; `secrets` maps an
// address (127.0.0.1, 0.0.0.0) to its file's text.
function fakeFs(secrets) {
  return {
    readFileSync(file) {
      for (const [address, secret] of Object.entries(secrets)) {
        if (file === path.posix.join(HOME, "run", `gateway-5476-${address}.secret`)) return `${secret}\n`;
      }
      throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
    },
  };
}

// `answers` is one reply per request, in order: {status, body} | {error: true}
// | {timeout: true}. Each request is recorded with its options and body.
function fakeHttp(answers) {
  const requests = [];
  return {
    requests,
    request(options, callback) {
      const req = new EventEmitter();
      req.destroy = () => {};
      req.end = (body) => {
        requests.push({ options, body });
        const answer = answers[requests.length - 1] || { error: true };
        queueMicrotask(() => {
          if (answer.error) { req.emit("error", new Error("ECONNREFUSED")); return; }
          if (answer.timeout) { req.emit("timeout"); return; }
          const res = new EventEmitter();
          res.statusCode = answer.status;
          res.resume = () => {};
          callback(res);
          if (answer.body !== undefined) res.emit("data", Buffer.from(answer.body));
          res.emit("end");
        });
      };
      return req;
    },
  };
}

async function ask(answers, { secrets = { "127.0.0.1": "live" }, backendUrl = URL_V4, ...options } = {}) {
  const httpMod = fakeHttp(answers);
  const result = await askGatewayIdle({
    backendUrl, kirocrewHome: HOME, httpMod, fsMod: fakeFs(secrets), pathMod: path.posix, ...options,
  });
  return { result, requests: httpMod.requests };
}

test("an idle answer reads as idle, a busy one carries its counts", async () => {
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"idle": true}' }])).result, { state: "idle" });
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"idle": false, "turns": 2, "background": 1}' }])).result,
    { state: "busy", turns: 2, background: 1 });
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"idle": false, "turns": -3, "background": 1.5}' }])).result,
    { state: "busy", turns: 0, background: 0 }, "negative or fractional counts read as 0");
});

test("an idle or busy answer carries the gateway's held_off reason back; a missing, empty or non-string one is dropped", async () => {
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"idle": true, "held_off": "removal_in_progress"}' }])).result,
    { state: "idle", heldOff: "removal_in_progress" });
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"idle": true, "held_off": "cutover"}' }], { commit: true })).result,
    { state: "idle", heldOff: "cutover" }, "a commit's answer carries it too");
  assert.deepStrictEqual(
    (await ask([{ status: 200, body: '{"idle": false, "turns": 1, "background": 0, "held_off": "cutover"}' }])).result,
    { state: "busy", turns: 1, background: 0, heldOff: "cutover" });
  for (const heldOff of ['""', "null", "true", "7", '["cutover"]', '{"why": "cutover"}']) {
    assert.deepStrictEqual((await ask([{ status: 200, body: `{"idle": true, "held_off": ${heldOff}}` }])).result,
      { state: "idle" }, heldOff);
    assert.deepStrictEqual((await ask([{ status: 200, body: `{"idle": false, "turns": 2, "held_off": ${heldOff}}` }])).result,
      { state: "busy", turns: 2, background: 0 }, heldOff);
  }
});

test("a route or body the gateway does not know reads as unsupported; other failures as down", async () => {
  for (const status of [400, 401, 403, 404, 405, 503]) {
    assert.deepStrictEqual((await ask([{ status }])).result, { state: "unsupported" }, String(status));
  }
  assert.deepStrictEqual((await ask([{ status: 500 }])).result, { state: "down" });
  assert.deepStrictEqual((await ask([{ error: true }])).result, { state: "down" });
  assert.deepStrictEqual((await ask([{ timeout: true }])).result, { state: "down" });
});

test("an answer that cannot be read is unsupported", async () => {
  for (const body of ["not json", "x".repeat(64 * 1024 + 1), '{"turns": 1}']) {
    assert.deepStrictEqual((await ask([{ status: 200, body }])).result, { state: "unsupported" }, body.slice(0, 20));
  }
});

test("a commit's unreadable answer is no answer, and is not sent again under another secret", async () => {
  const two = { "127.0.0.1": "first", "0.0.0.0": "second" };
  for (const body of ["not json", "x".repeat(64 * 1024 + 1), '{"turns": 1}']) {
    const replies = [{ status: 200, body }, { status: 200, body: '{"idle": true}' }];
    const commit = await ask(replies, { secrets: two, commit: true });
    assert.deepStrictEqual(commit.result, { state: "down" }, body.slice(0, 20));
    assert.strictEqual(commit.requests.length, 1, body.slice(0, 20));
    const plain = await ask([{ status: 200, body }], {});
    assert.deepStrictEqual(plain.result, { state: "unsupported" }, body.slice(0, 20));
  }
});

test("a release the gateway answered reads as released, and stops the walk", async () => {
  for (const body of ['{"released": true}', '{"released": false}']) {
    const { result, requests } = await ask([{ status: 200, body }, { status: 200, body }],
      { secrets: { "127.0.0.1": "first", "0.0.0.0": "second" }, release: true });
    assert.strictEqual(result.state, "released", body);
    assert.strictEqual(requests.length, 1, body);
  }
});

test("a release answer says whether the gateway was holding turns back", async () => {
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"released": true}' }], { release: true })).result,
    { state: "released", released: true });
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"released": false}' }], { release: true })).result,
    { state: "released", released: false }, "nothing was held: a hold the gateway takes later is not released by this");
});

test("a stale entry refused before the live one does not hide the live answer", async () => {
  const { result, requests } = await ask([{ status: 403 }, { status: 200, body: '{"idle": true}' }],
    { secrets: { "127.0.0.1": "stale", "0.0.0.0": "live" } });
  assert.deepStrictEqual(result, { state: "idle" });
  assert.deepStrictEqual(requests.map((r) => r.options.headers["X-Internal-Secret"]), ["stale", "live"]);
});

test("a candidate that got no answer outranks another's refusal", async () => {
  const { result } = await ask([{ timeout: true }, { status: 403 }],
    { secrets: { "127.0.0.1": "first", "0.0.0.0": "second" } });
  assert.deepStrictEqual(result, { state: "down" });
});

test("a commit is not sent again under another secret after no answer", async () => {
  const { result, requests } = await ask([{ timeout: true }, { status: 200, body: '{"idle": true}' }],
    { secrets: { "127.0.0.1": "first", "0.0.0.0": "second" }, commit: true });
  assert.deepStrictEqual(result, { state: "down" });
  assert.strictEqual(requests.length, 1);
});

test("the listener's secret goes in X-Internal-Secret, and the body names the one flag", async () => {
  for (const [options, body] of [[{}, "{}"], [{ commit: true }, '{"commit":true}'], [{ release: true }, '{"release":true}']]) {
    const { requests } = await ask([{ status: 200, body: '{"idle": true}' }], options);
    assert.strictEqual(requests.length, 1);
    const { headers, method, path: urlPath } = requests[0].options;
    assert.strictEqual(method, "POST");
    assert.strictEqual(urlPath, "/api/restart/when-idle");
    assert.strictEqual(headers["X-Internal-Secret"], "live");
    assert.strictEqual(headers["X-Local-Secret"], undefined);
    assert.strictEqual(requests[0].body, body);
  }
});

test("a target that is not http loopback, or a home with no listener secret, is sent nothing", async () => {
  for (const options of [
    { backendUrl: "https://127.0.0.1:5476" },
    { backendUrl: "http://devbox.example:5476" },
    { secrets: {} },
  ]) {
    const { result, requests } = await ask([{ status: 200, body: '{"idle": true}' }], options);
    assert.deepStrictEqual(result, { state: "down" }, JSON.stringify(options));
    assert.strictEqual(requests.length, 0, JSON.stringify(options));
  }
});

test("a plain ask waits 5 seconds, a commit longer than the gateway's 30 second drain, and an explicit timeout wins", async () => {
  const timeout = async (options) => (await ask([{ status: 200, body: '{"idle": true}' }], options))
    .requests[0].options.timeout;
  assert.strictEqual(await timeout({}), 5000);
  assert.strictEqual(await timeout({ commit: true }), 40_000);
  assert.ok(await timeout({ commit: true }) > 30_000, "a commit that is still draining is not read as no answer");
  assert.strictEqual(await timeout({ commit: true, timeoutMs: 1234 }), 1234);
});

test("an idle answer carries the gateway's cron_claims count; a missing or malformed one is dropped", async () => {
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"idle": true, "cron_claims": 0}' }], { commit: true })).result,
    { state: "idle", cronClaims: 0 });
  assert.deepStrictEqual((await ask([{ status: 200, body: '{"idle": true, "cron_claims": 3}' }], { commit: true })).result,
    { state: "idle", cronClaims: 3 });
  for (const claims of ["-1", "1.5", '"0"', "null", "true"]) {
    assert.deepStrictEqual((await ask([{ status: 200, body: `{"idle": true, "cron_claims": ${claims}}` }], { commit: true })).result,
      { state: "idle" }, claims);
  }
});

async function cronJobs(answers, { secrets = { "127.0.0.1": "live" } } = {}) {
  const httpMod = fakeHttp(answers);
  const result = await askGatewayCronJobs({
    backendUrl: URL_V4, kirocrewHome: HOME, httpMod, fsMod: fakeFs(secrets), pathMod: path.posix,
  });
  return { result, requests: httpMod.requests };
}

test("the job list proves no cron run only when every job is disabled and none is running", async () => {
  const list = (jobs) => [{ status: 200, body: JSON.stringify({ jobs }) }];
  assert.deepStrictEqual((await cronJobs(list([]))).result, { state: "none" });
  assert.deepStrictEqual((await cronJobs(list([{ enabled: false }, { enabled: false, is_running: false }]))).result,
    { state: "none" });
  for (const job of [{ enabled: true }, { enabled: false, is_running: true }, {}, { enabled: "false" }]) {
    assert.deepStrictEqual((await cronJobs(list([{ enabled: false }, job]))).result, { state: "some" }, JSON.stringify(job));
  }
});

test("the job list is a GET with the listener's secret; any failure is unknown", async () => {
  const { requests } = await cronJobs([{ status: 200, body: '{"jobs": []}' }]);
  assert.strictEqual(requests[0].options.method, "GET");
  assert.strictEqual(requests[0].options.path, "/api/crons");
  assert.strictEqual(requests[0].options.headers["X-Internal-Secret"], "live");
  for (const answers of [
    [{ status: 403, body: "{}" }], [{ status: 200, body: "not json" }], [{ status: 200, body: '{"jobs": {}}' }],
    [{ error: true }], [{ timeout: true }],
  ]) {
    assert.deepStrictEqual((await cronJobs(answers)).result, { state: "unknown" }, JSON.stringify(answers));
  }
  assert.deepStrictEqual((await cronJobs([], { secrets: {} })).result, { state: "unknown" }, "no secret, no ask");
});
