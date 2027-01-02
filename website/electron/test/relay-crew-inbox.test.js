"use strict";

// The bell's requests to a relay Crew (relay-crew-inbox.js): the closed list of
// routes, what is sent, and that nothing but a status and a JSON body comes back.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { inboxRequest, redactRead, requestCrewInbox } = require("../relay-crew-inbox");
const { createRelayCrewOpener } = require("../relay-crew-open");
const { createRelayCrewRenewal } = require("../relay-crew-renewal");
const { createTokenHolder } = require("../relay-crew-window");

const ORIGIN = "https://abcdefghij0123456789.relay.example.test";
const TOKEN = "tok-SECRET-0123456789abcdef";
const HEADER = "Kiro-Relay-Authorization";
const TARGET = "origin=coordinator&slot=&instance=i1";

test("each listed route is rebuilt from its checked parts", () => {
  const cases = [
    ["GET", "api/notifications/inbox?whole=1&all=1", undefined, "/api/notifications/inbox?whole=1", undefined],
    ["POST", "api/notifications/inbox/dismiss", { ids: ["a"] }, "/api/notifications/inbox/dismiss", { ids: ["a"] }],
    ["DELETE", "api/notifications", { ts: "1" }, "/api/notifications", { ts: "1" }],
    ["POST", "api/notifications/mute", { ts: "1", channel: "system.cron" }, "/api/notifications/mute", { ts: "1" }],
    ["POST", "api/ask-question/ask%3A1/answer", { answers: { q: "a" }, dismissed: true }, "/api/ask-question/ask%3A1/answer", { answers: { q: "a" } }],
    // An approval's body is never the dashboard's: it could ask for the whole session.
    ["POST", `api/approvals/ap1/approve?${TARGET}&trust=1`, { action: "approve_session" }, `/api/approvals/ap1/approve?${TARGET}`, {}],
    ["POST", `api/approvals/ap1/reject_once?${TARGET}`, {}, `/api/approvals/ap1/reject_once?${TARGET}`, {}],
    ["POST", "api/crons/job1/ack", { ts: "1", summary: "s", all: true }, "/api/crons/job1/ack", { ts: "1", summary: "s" }],
    ["POST", "api/chat/slots/s1/approve", { action: "approved", origin: "native", request_id: "r", request_mid: "m", scope: "session" },
      "/api/chat/slots/s1/approve", { action: "approved", origin: "native", request_id: "r", request_mid: "m" }],
    ["POST", "api/chat?ws=1", { message: "Red", slot: "s1", answers: "t1", agent: "other" }, "/api/chat?ws=1", { message: "Red", slot: "s1", answers: "t1" }],
  ];
  for (const [method, path, body, pathname, sent] of cases) {
    const request = inboxRequest(method, path, body);
    assert.ok(request, `${method} ${path}`);
    assert.equal(request.pathname, pathname);
    assert.deepEqual(request.json === undefined ? undefined : JSON.parse(request.json), sent, path);
  }
});

test("anything off the list is refused", () => {
  const cases = [
    ["POST", "api/notifications/inbox", {}],
    ["GET", "api/notifications/inbox"],
    ["GET", "api/notifications/inbox?whole=0"],
    ["GET", "api/notifications"],
    ["GET", "/api/notifications/inbox?whole=1"],
    ["GET", "api/config"],
    ["GET", "api/x/../notifications/inbox?whole=1"],
    ["GET", "api/%2e%2e/notifications/inbox?whole=1"],
    ["POST", "api/ask-question/a%2Fb/answer", { answers: {} }],
    ["POST", "api/ask-question/../answer", { answers: {} }],
    ["POST", "api/ask-question/%zz/answer", { answers: {} }],
    ["POST", "api/approvals/ap1/approve", {}],
    ["POST", "api/approvals/ap1/approve?origin=native&slot=s&instance=i", {}],
    ["POST", "api/approvals/ap1/approve?origin=coordinator&slot=s&instance=", {}],
    ["POST", `api/approvals/ap1/approve_session?${TARGET}`, {}],
    ["POST", "api/chat/slots/s1/approve", { action: "approved_session", origin: "native", request_id: "r", request_mid: "m" }],
    ["POST", "api/chat/slots/s1/approve", { action: "approved", origin: "native", request_id: "r" }],
    ["POST", "api/chat/slots/s1/clear", {}],
    ["POST", "api/chat", { message: "m", slot: "s" }],
    ["POST", "api/chat?ws=1", { message: "m" }],
    // It names no wait, so the Crew could not check that one is still open.
    ["POST", "api/chat?ws=1", { message: "m", slot: "s" }],
    ["POST", "api/ask-question/a1/answer", { dismissed: true }],
    ["POST", "api/ask-question/a1/answer", { answers: {} }],
    ["POST", "api/crons/job1/ack", { summary: "s" }],
    ["POST", "api/notifications/ack", {}],
    ["DELETE", "api/notifications", {}],
    ["POST", "api/notifications/inbox/dismiss", { ids: [] }],
    ["POST", "api/chat?ws=1", { message: "m", slot: "s", answers: ["x"] }],
    ["POST", "api/notifications/ack", "text"],
    ["POST", "api/notifications/ack", [1]],
    ["POST", "api/notifications/ack", { ts: "x".repeat(300 * 1024) }],
    [undefined, undefined],
  ];
  for (const [method, path, body] of cases) assert.equal(inboxRequest(method, path, body), null, `${method} ${path}`);
});

function crew(answer) {
  const calls = [];
  const session = { fetch: async (url, options) => { calls.push({ url, options }); return answer(); } };
  return { calls, target: { session, origin: ORIGIN, header: HEADER, getToken: () => TOKEN } };
}
const json = (value, status = 200) => new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json", "x-secret": TOKEN } });

test("the request carries the token and the Crew's own origin, and only status and body come back", async () => {
  const c = crew(() => json({ enabled: true, items: [] }));
  const reply = await requestCrewInbox(c.target, { method: "GET", path: "api/notifications/inbox?whole=1" });
  assert.deepEqual(reply, { status: 200, body: { enabled: true, items: [] } });
  assert.equal(c.calls[0].url, `${ORIGIN}/api/notifications/inbox?whole=1`);
  assert.equal(c.calls[0].options.headers[HEADER], `Bearer ${TOKEN}`);
  assert.equal(c.calls[0].options.headers.Origin, ORIGIN);
  assert.equal(c.calls[0].options.redirect, "error");
  assert.ok(!JSON.stringify(reply).includes(TOKEN));
});

test("a refused route, a missing token, a failed or unreadable answer each say so without a request detail", async () => {
  const ask = { method: "GET", path: "api/notifications/inbox?whole=1" };
  const c = crew(() => json({}));
  assert.deepEqual(await requestCrewInbox(c.target, { method: "GET", path: "api/config" }), { status: 403, body: { code: "relay_route_denied" } });
  assert.deepEqual(await requestCrewInbox({ ...c.target, getToken: () => null }, ask), { status: 503, body: { code: "proxy_peer_not_connected" } });
  assert.equal(c.calls.length, 0);
  const cases = [
    [() => { throw new Error(`net::ERR ${ORIGIN}`); }, 503, "proxy_peer_not_connected"],
    [() => new Response("404: Not Found", { status: 404, headers: { "content-type": "text/plain" } }), 502, "proxy_content_type_refused"],
    // The relay's own error page is not an old Crew's missing route.
    [() => new Response("<html>", { status: 504, headers: { "content-type": "text/html" } }), 504, "relay_reply_not_json"],
    [() => new Response("<html>", { headers: { "content-type": "text/html" } }), 502, "relay_reply_not_json"],
    [() => new Response("{", { headers: { "content-type": "application/json" } }), 502, "relay_reply_unreadable"],
    [() => json("x".repeat(5 * 1024 * 1024)), 502, "relay_reply_too_large"],
  ];
  for (const [answer, status, code] of cases) {
    assert.deepEqual(await requestCrewInbox(crew(answer).target, ask), { status, body: { code } });
  }
  // A refusal and an answer's reply bring a code and flags, never the Crew's text.
  const said = { code: "wait_over", error: TOKEN, ok: false, detail: { a: 1 } };
  assert.deepEqual(await requestCrewInbox(crew(() => json(said, 409)).target, ask), { status: 409, body: { ok: false, code: "wait_over" } });
  const dismiss = { method: "POST", path: "api/notifications/inbox/dismiss", body: { ids: ["a"] } };
  assert.deepEqual(await requestCrewInbox(crew(() => json({ ok: true, dismissed: ["a", TOKEN, 1], note: "x" })).target, dismiss), { status: 200, body: { ok: true, dismissed: ["a"] } });
  // Nor through a word it calls a code, or ids no removal asked for.
  for (const from of [{ code: TOKEN, dismissed: [TOKEN] }, { code: { a: TOKEN }, dismissed: TOKEN }]) {
    assert.deepEqual(await requestCrewInbox(crew(() => json(from, 503)).target, ask), { status: 503, body: { code: "relay_refused" } });
  }
});

test("a read is redacted by this gateway in the dashboard's session, and fails when it cannot be", async () => {
  const GATEWAY = "http://localhost:5476";
  const read = { status: 200, body: { items: [{ title: "raw words" }] }, windowFocused: true };
  const c = crew(() => json({ reply: { items: [{ title: "clean words" }] } }));
  const target = (session) => ({ session, backendUrl: `${GATEWAY}/chat` });
  assert.deepEqual(await redactRead(target(c.target.session), read), { status: 200, body: { items: [{ title: "clean words" }] }, windowFocused: true });
  const [{ url, options }] = c.calls;
  assert.deepEqual([url, options.method, options.headers.Origin, options.credentials, options.redirect],
    [`${GATEWAY}/api/relay-viewer/redact`, "POST", GATEWAY, "include", "error"]);
  assert.deepEqual(JSON.parse(options.body), { reply: read.body });
  const answers = [() => json({ code: "x" }, 500), () => new Response("{"), () => { throw new Error("raw words"); }];
  for (const answer of answers) {
    assert.deepEqual(await redactRead(target(crew(answer).target.session), read), { status: 502, body: { code: "relay_reply_unredacted" } });
  }
  // A sign-in this gateway refuses keeps its status: the bell then drops what it listed.
  for (const status of [401, 403]) {
    assert.deepEqual(await redactRead(target(crew(() => json({ code: "x" }, status)).target.session), read), { status, body: { code: "relay_local_sign_in" } });
  }
  // A failed read holds no text of the Crew's, so it is passed on as it is.
  const refused = { status: 403, body: { code: "relay_access_ended" } };
  assert.deepEqual(await redactRead(target(c.target.session), refused), refused);
  assert.equal(c.calls.length, 1);
});

test("reading a hidden pane's Crew keeps its token renewed; one that is closed or refused answers not connected", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const id = "a1b2c3d4e5f6g7h8i9j0k1";
  let mints = 0;
  const asked = [];
  let hide;
  let closed = false;
  const pane = {
    isClosed: () => closed, close() { closed = true; }, reload() {}, onClosed() {}, onMainFrameStatus() {}, onUnreachable() {}, onNoticeAction() {},
    onChord() {}, onVisibilityChange: (cb) => { hide = cb; },
    requestInbox: async (request) => { asked.push(request); return { status: 200, body: {} }; },
  };
  const opener = createRelayCrewOpener({
    requestToken: async () => { mints += 1; return { ok: true, grant: { accessToken: TOKEN, expiresAt: 1300, renewInSeconds: 240, serverDate: 1000 }, crewUrl: ORIGIN, relayDomain: "relay.example.test", name: "Team" }; },
    openWindow: () => { throw new Error("no window"); }, openPane: () => pane,
    createRenewal: createRelayCrewRenewal, createTokenHolder, timers: { setTimeout: () => null, clearTimeout() {} },
  });
  const ask = { method: "GET", path: "api/notifications/inbox?whole=1" };
  const lost = { status: 503, body: { code: "proxy_peer_not_connected" } };
  assert.deepEqual(await opener.inbox(id, ask), lost);
  await opener.open(id, { parent: {}, dashboard: { webContents: { isDestroyed: () => false, send() {} } }, bounds: {} });
  hide(true);
  const settle = () => new Promise((resolve) => { setImmediate(resolve); });
  const later = async () => { t.mock.timers.tick(241_000); await settle(); };
  // Unread, a hidden pane renews once and then parks; the next read mints first.
  await later(); await later(); await later();
  assert.equal(mints, 2);
  assert.deepEqual(await opener.inbox(id, ask), { status: 200, body: {} });
  assert.equal(mints, 3);
  // Read in between, it keeps renewing.
  for (let i = 0; i < 3; i += 1) { await later(); await opener.inbox(id, ask); }
  assert.equal(mints, 6);
  assert.equal(asked.length, 4);
  opener.closeAll("SIGNED_OUT");
  assert.deepEqual(await opener.inbox(id, ask), lost);
  assert.equal(asked.length, 4);
});

test("a request during a renewal waits for its token, and access that ended is said as such", async (t) => {
  const id = "a1b2c3d4e5f6g7h8i9j0k1";
  let answer = async () => ({ ok: true, grant: { accessToken: TOKEN, expiresAt: 1300, renewInSeconds: 240, serverDate: 1000 }, crewUrl: ORIGIN, relayDomain: "relay.example.test", name: "Team" });
  const asked = [];
  const heard = [];
  const status = (code) => heard.forEach((cb) => cb(code));
  const pane = {
    isClosed: () => false, close() {}, focus() {}, reload() {}, onClosed() {}, onMainFrameStatus: (cb) => { heard.push(cb); }, onUnreachable() {}, onNoticeAction() {},
    onChord() {}, onVisibilityChange() {}, showNotice() {},
    requestInbox: async (request) => { asked.push(request); return { status: 200, body: {} }; },
  };
  const opener = createRelayCrewOpener({
    requestToken: () => answer(), openWindow: () => { throw new Error("no window"); }, openPane: () => pane,
    createRenewal: createRelayCrewRenewal, createTokenHolder, timers: { setTimeout: () => null, clearTimeout() {} },
  });
  t.after(() => opener.closeAll("TEST_OVER"));
  const ask = { method: "GET", path: "api/notifications/inbox?whole=1" };
  await opener.open(id, { parent: {}, dashboard: { webContents: { isDestroyed: () => false, send() {} } }, bounds: {} });
  const granted = await answer();
  let mint;
  answer = () => new Promise((resolve) => { mint = resolve; });
  status(401); // the page was refused, so a mint starts
  const both = [opener.inbox(id, ask), opener.inbox(id, ask)];
  await new Promise((resolve) => { setImmediate(resolve); });
  assert.equal(asked.length, 0);
  mint(granted);
  assert.deepEqual(await Promise.all(both), [{ status: 200, body: {} }, { status: 200, body: {} }]);
  answer = async () => ({ ok: false, code: "CREW_ACCESS_NOT_GRANTED" });
  status(401);
  const ended = await opener.inbox(id, ask);
  assert.deepEqual(ended, { status: 403, body: { code: "relay_access_ended" } });
  assert.equal(asked.length, 2);
  // An offline Crew is an outage: what it listed stays.
  answer = async () => granted;
  await opener.open(id, { parent: {}, dashboard: { webContents: { isDestroyed: () => false, send() {} } }, bounds: {} });
  assert.equal((await opener.inbox(id, ask)).status, 200);
  answer = async () => ({ ok: false, code: "CREW_OFFLINE" });
  status(401);
  assert.deepEqual(await opener.inbox(id, ask), { status: 503, body: { code: "proxy_peer_not_connected" } });
});
