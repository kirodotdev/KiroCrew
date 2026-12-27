"use strict";

// Which dashboard address a hosted app window may bring the dashboard to: a page
// that only shows something, on the gateway's own origin, with view parameters only.

const test = require("node:test");
const assert = require("node:assert");

const { appWindowRoute } = require("../app-window-route");

const BASE = "http://127.0.0.1:5476";

/** The address opened for *raw*, null when it is refused. */
const opens = (raw, base = BASE) => appWindowRoute(raw, base).route ?? null;

test("a page of the dashboard is taken as it is, with what picks its view", () => {
  for (const route of [
    "/settings/chat/sessions?highlight=key%3Adashboard.default_approval_mode",
    "/settings/chat",
    "/settings/security/redaction",
    "/settings/security/approvalFlow",
    "/settings/about",
    "/settings",
    "/settings/connections",
    "/settings/security/soft_confirm",
    "/capabilities?tab=crews",
    "/capabilities?tab=mcp-servers&server=a%20b",
    "/capabilities?tab=templates&template=mine",
    "/developer?tab=feature-previews",
    "/apps",
    "/apps/detail/pets",
    "/chat?history=1",
    "/chat?sid=chat-1&live=abc",
    "/chat?slot=chat-1",
    "/chat/some-title?sid=a&msg=1&mid=m",
    "/settings/security/approvalFlow#approval-modes",
    "/settings/chat?highlight=key%3Ax#part_2-b",
    "/settings/memory?focus=lessons&lesson=lesson.a1&store=mine",
    "/settings/developer/system?plane=services",
    "/settings?tab=chat&sub=models",
    "/capabilities?tab=crews&crew=mate&pane=capabilities",
    "/mcp?view=sharing",
    "/schedule?job=j1&tab=logs",
    "/artifacts?folder=f1",
    "/notifications?note_key=config-syntax-error",
    "/artifacts?touched_by=chat-1",
    "/artifacts/my-page",
    "/chat?sid=chat-1",
    "/projects?applied=t1",
    "/crew-board?conductor=chat-1",
    "/hooks",
    "/session-dashboards",
  ]) {
    assert.strictEqual(opens(route), route);
  }
});

test("what is not a path on the gateway's own origin is refused", () => {
  for (const route of [
    undefined, null, 7, {}, "", "settings", "https://example.com/settings", "javascript:alert(1)",
    "//example.com/settings", "/\\example.com/settings", "/settings\\x", "/settings\n", "/settings\u0000",
    "/settings\u007f", `/settings/${"a".repeat(600)}`, "/settings/..//example.com/x",
  ]) {
    assert.strictEqual(opens(route), null, String(route));
  }
  assert.strictEqual(opens("/settings", "not a url"), null);
});

test("an address that acts as it loads, or is no page, is refused however it is spelled", () => {
  for (const route of [
    "/", "/go/tour/first", "/GO/tour/first", "/%67o/tour/first", "/artifacts/../go/tour/first",
    "/artifacts/%2e%2e/go/tour/first", "/share?text=hi", "/terminal", "/onboarding", "/members",
    "/members?member=mate", "/api/sessions", "/artifacts/../api/sessions", "/popout/chat?sid=a",
    "/embed/sessions", "/some-app",
    "/chat", "/chat?sid=", "/chat?new=1", "/chat/some-title", "/chat?live=abc", "/chat?crew=lab&crewSid=k", "/chat?sid=a&crew=lab",
    "/apps/pets", "/Apps/pets", "/apps/detail", "/apps/detail/../pets", "/apps/-/updates",
    "/deploy", "/artifacts/deploy", "/artifacts/Deploy", "/artifacts/%64eploy", "/artifacts/deploy/",
    "/artifacts/remote/store/x", "/developer/layout-editor", "/settings/chat/models/x/y",
    "/settings/../deploy", "/projects/x", "/channels/x",
  ]) {
    assert.strictEqual(opens(route), null, route);
  }
});

test("a known act is left out, and the page opens without it", () => {
  for (const [route, opened] of [
    ["/projects?applied=t1&autoRun=true", "/projects?applied=t1"],
    ["/projects?applied=t1&%61utoRun=true", "/projects?applied=t1"],
    ["/chat?sid=chat-1&new=1&prefill=hi&autoSend=1&newSession=1&token=abc", "/chat?sid=chat-1"],
    ["/chat?sid=a%26new%3D1", "/chat?sid=a%26new%3D1"],
    ["/settings/computer-use?setup=1", "/settings/computer-use"],
    ["/settings/instances?host=h&port=1&name=n", "/settings/instances"],
    ["/capabilities?tab=crews&new=1", "/capabilities?tab=crews"],
  ]) {
    assert.strictEqual(opens(route), opened, route);
  }
});

test("a parameter nobody listed refuses the address, and the reason names it without its value", () => {
  for (const [route, name] of [
    ["/settings/chat?later=hunter2", "later"],
    ["/settings/chat?focus=hunter2", "focus"],
    ["/projects?applied=t1&step=hunter2", "step"],
    ["/schedule?job=j1&denyRule=hunter2", "denyRule"],
    ["/notifications?note=hunter2", "note"],
    ["/chat?sid=a&crew=hunter2", "crew"],
    ["/artifacts/my-page?x=", "x"],
    ["/settings?hunter2%20x=1", "(not a plain name)"],
  ]) {
    assert.deepStrictEqual(appWindowRoute(route, BASE), { refused: `unknown parameter ${name}` }, route);
  }
});

test("a fragment is one plain name, or the address is refused", () => {
  for (const fragment of [
    "#", "#a b", "#a%20b", "#a.b", "#a/b", "#a=1", "#a#b", "#a?new=1", "#<b>", "#:~:text=x", "#\n", "#a\\b", "#\u00e9",
    `#${"a".repeat(65)}`,
  ]) {
    assert.strictEqual(opens(`/settings/chat${fragment}`), null, fragment);
  }
  assert.strictEqual(opens("/go/x#part"), null);
});
