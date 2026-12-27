"use strict";

// Which dashboard address a hosted app window may bring the dashboard to: a page
// that only shows something, on the gateway's own origin, with view parameters only.

const test = require("node:test");
const assert = require("node:assert");

const { appWindowRoute } = require("../app-window-route");

const BASE = "http://127.0.0.1:5476";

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
    "/artifacts?touched_by=chat-1",
    "/artifacts/my-page",
    "/chat?sid=chat-1",
    "/projects?applied=t1",
    "/crew-board?conductor=chat-1",
    "/hooks",
    "/session-dashboards",
  ]) {
    assert.strictEqual(appWindowRoute(route, BASE), route);
  }
});

test("what is not a path on the gateway's own origin is refused", () => {
  for (const route of [
    undefined, null, 7, {}, "", "settings", "https://example.com/settings", "javascript:alert(1)",
    "//example.com/settings", "/\\example.com/settings", "/settings\\x", "/settings\n", "/settings\u0000",
    "/settings\u007f", "/settings#x", `/settings/${"a".repeat(600)}`, "/settings/..//example.com/x",
  ]) {
    assert.strictEqual(appWindowRoute(route, BASE), null, String(route));
  }
  assert.strictEqual(appWindowRoute("/settings", "not a url"), null);
});

test("an address that acts as it loads, or is no page, is refused however it is spelled", () => {
  for (const route of [
    "/", "/go/tour/first", "/GO/tour/first", "/%67o/tour/first", "/artifacts/../go/tour/first",
    "/artifacts/%2e%2e/go/tour/first", "/share?text=hi", "/terminal", "/onboarding", "/members",
    "/members?member=mate", "/api/sessions", "/artifacts/../api/sessions", "/popout/chat?sid=a",
    "/embed/sessions", "/some-app",
    "/chat", "/chat?sid=", "/chat?new=1", "/chat/some-title", "/chat/some-title?sid=a",
    "/apps/pets", "/Apps/pets", "/apps/detail", "/apps/detail/../pets", "/apps/-/updates",
    "/deploy", "/artifacts/deploy", "/artifacts/Deploy", "/artifacts/%64eploy", "/artifacts/deploy/",
    "/artifacts/remote/store/x", "/developer/layout-editor", "/settings/chat/models/x",
    "/settings/../deploy", "/projects/x", "/channels/x",
  ]) {
    assert.strictEqual(appWindowRoute(route, BASE), null, route);
  }
});

test("a parameter that makes a page act is left out", () => {
  for (const [route, opened] of [
    ["/projects?applied=t1&autoRun=true", "/projects?applied=t1"],
    ["/projects?applied=t1&%61utoRun=true", "/projects?applied=t1"],
    ["/chat?sid=chat-1&new=1&prefill=hi", "/chat?sid=chat-1"],
    ["/chat?token=abc&sid=chat-1&crew=lab&crewSid=k", "/chat?sid=chat-1"],
    ["/chat?sid=a%26new%3D1", "/chat?sid=a%26new%3D1"],
    ["/settings/computer-use?setup=1", "/settings/computer-use"],
    ["/settings/instances?host=h&port=1&name=n", "/settings/instances"],
    ["/settings/chat?tab=connections", "/settings/chat"],
    ["/capabilities?tab=crews&new=1&crew=mate", "/capabilities?tab=crews"],
    ["/notifications?note=1", "/notifications"],
  ]) {
    assert.strictEqual(appWindowRoute(route, BASE), opened, route);
  }
});
