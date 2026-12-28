"use strict";

// The gateway pins a borrowed session to the loopback address the window signed in
// from, so a request that carries its cookie must go over the window's network stack
// (gateway-request.js). Everything else stays on Node's.

const test = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");

const { requestGateway, sessionFetch } = require("../gateway-request");

/** What a caller sees: the answer's status and body, or how the request failed. */
function ask(url, options, cookieFetch) {
  return new Promise((resolve) => {
    const req = requestGateway(url, options, (res) => {
      let data = "";
      res.on("data", (c) => { data += c; });
      res.on("end", () => resolve({ status: res.statusCode, data }));
      res.on("error", () => resolve({ failed: "response" }));
    }, cookieFetch);
    req.on("error", (err) => resolve({ failed: err.message }));
    req.on("timeout", () => { req.destroy(); resolve({ failed: "timeout" }); });
    req.end();
  });
}

const COOKIE = { Cookie: "mc_token_5476=v" };
const URL_ = "http://localhost:5476/api/apps";

test("a cookie goes over the window's stack, with its method and header", async () => {
  const sent = [];
  const cookieFetch = async (url, init) => {
    sent.push([url, init.method, init.headers, init.redirect]);
    return { status: 403, text: async () => "{\"error\":\"x\"}" };
  };
  const answer = await ask(URL_, { method: "POST", timeout: 5000, headers: COOKIE }, cookieFetch);
  assert.deepEqual(answer, { status: 403, data: "{\"error\":\"x\"}" });
  assert.deepEqual(sent, [[URL_, "POST", COOKIE, "manual"]]);
});

test("a request without a cookie, or outside Electron, stays on Node's stack", async (t) => {
  const seen = [];
  const server = http.createServer((req, res) => { seen.push(req.headers.cookie); res.end("[]"); });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const url = `http://127.0.0.1:${server.address().port}/`;
  const never = () => assert.fail("sent over the window's stack");
  assert.deepEqual(await ask(url, { timeout: 5000, headers: {} }, never), { status: 200, data: "[]" });
  assert.deepEqual(await ask(url, { timeout: 5000, headers: COOKIE }, null), { status: 200, data: "[]" });
  assert.deepEqual(seen, [undefined, COOKIE.Cookie]);
});

test("a failed, a cut off and a silent answer each end the request once", async () => {
  const down = async () => { throw new Error("refused"); };
  assert.deepEqual(await ask(URL_, { headers: COOKIE }, down), { failed: "refused" });
  const cut = async () => ({ status: 200, text: async () => { throw new Error("aborted"); } });
  assert.deepEqual(await ask(URL_, { headers: COOKIE }, cut), { failed: "aborted" });
  let aborted = false;
  const silent = (_url, { signal }) => new Promise((_resolve, reject) => {
    signal.addEventListener("abort", () => { aborted = true; reject(new Error("late")); });
  });
  assert.deepEqual(await ask(URL_, { timeout: 1, headers: COOKIE }, silent), { failed: "timeout" });
  assert.equal(aborted, true, "a request given up is also cancelled");
});

test("the window's fetch is Electron's, and null where there is none", async () => {
  const net = { fetch(url, init) { return [this === net, url, init]; } };
  assert.deepEqual(sessionFetch(net)("u", 1), [true, "u", 1]);
  assert.equal(sessionFetch(undefined), null);
  assert.equal(sessionFetch({}), null);
});
