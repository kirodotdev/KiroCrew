"""The embed page, the embed credential and ``POST /v1/crew/approvals/{approval_id}/decision``.

The turns run through ``POST /v1/responses`` on ``test_crew_api_grant_turn``'s harness,
whose middleware stands in for token auth, so each turn's session names the grant that
started it and its tool prompt is registered as the engine's request is. What token
auth itself lets through or refuses on the decision route is checked at the end,
through the real middleware.
"""

from __future__ import annotations

import asyncio
import html
import json
import shutil
import subprocess
from typing import Any
from unittest.mock import Mock

import pytest
import pytest_asyncio
from test_crew_api_app_credential import _bearer, _error, _grant, _send
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clear_nonces as _clear_nonces_fixture
from test_crew_api_app_credential import clock as _clock_fixture
from test_crew_api_app_credential import store as _store_fixture
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    BOT,
    GRANT,
    OTHER_GRANT,
    OWNER,
    ROSTER,
    _hermetic_home,
    _verify,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_public_approvals_app import AS_APP, AS_OTHER_APP, OWNER_ROUTE, _waiting
from test_crew_api_response_cancel_app import OWNERS_ASK, _Held
from test_crew_api_responses import _valid
from test_local_authorization import Clock, _tokens

from kiro_crew.dashboard import crew_api_embed as embed
from kiro_crew.dashboard import crew_api_grant_turn
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.routes import crew_api as crew_api_routes
from kiro_crew.dashboard.routes import local_authorization as local_authorization_routes
from kiro_crew.dashboard.token_auth_paths import is_embed_decision_request
from kiro_crew.shared_crew.decisions import approval_decision_id, decisions_for
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture
client = _grant_turn_client

JSON = {"Content-Type": "application/json"}


@pytest.fixture
def grants(monkeypatch) -> Mock:
    """The grant store of the grant turn tests, which also names each grant's app and
    says whether it works now."""
    found = Mock(
        spec=[
            "bots_a_turn_may_run",
            "memory_setting",
            "holds_scope",
            "grant",
            "active_now",
            "stopped_in_memory",
            "verify",
        ]
    )
    found.holds_scope.return_value = True
    found.bots_a_turn_may_run.side_effect = lambda grant_id, now_is: (
        [BOT] if grant_id in (GRANT, OTHER_GRANT) else []
    )
    found.memory_setting.return_value = "read"
    found.grant.side_effect = lambda grant_id: {"client_name": f"Notely <{grant_id}>"}
    found.active_now.return_value = True
    found.stopped_in_memory.return_value = False
    found.verify.side_effect = _verify
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: found)
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    return found


@pytest.fixture(autouse=True)
def _with_the_embed_page(_floor_monkeypatch) -> None:
    """The grant turn tests' app registers the Crew API slice; the embed page's own
    routes are in the local authorization slice, so they are registered beside it."""
    crew_api_only = crew_api_routes.register

    def both(app: Any) -> None:
        crew_api_only(app)
        local_authorization_routes.register(app)

    _floor_monkeypatch.setattr(crew_api_routes, "register", both)


_ANSWER_DRIVER = r"""
const scripts = SCRIPTS;
const results = [];
const tick = () => new Promise(setImmediate);
function page(source, fetch, timers = false, open = () => popup, origin = "http://localhost") {
  const elements = new Map();
  const listeners = {};
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, { hidden: true, addEventListener() {} });
    return elements.get(id);
  };
  const window = {
    addEventListener: (name, fn) => { listeners[name] = fn; },
    opener: { postMessage: (data) => { window.answer = data; } },
    open,
    closes: 0,
    close() { window.closes++; },
  };
  const document = {
    getElementById: get, visibilityState: "visible", hasFocus: () => true,
    addEventListener: (name, fn) => { listeners[name] = fn; },
  };
  // A timer runs at once only when asked, so Allow's one-second wait can be seen.
  const later = timers ? (fn) => { fn(); return 1; } : () => 1;
  new Function("window", "document", "location", "fetch", "setTimeout", "clearTimeout", source)(
    window, document, new URL(origin + "/?approval=apr_" + "0".repeat(32)),
    fetch, later, () => {},
  );
  return { window, listeners, get };
}
// A reply of status *o*, or 200 with the approval in state *o*.
const reply = (o) => {
  if (o === "network") throw new Error("offline");
  return { ok: typeof o === "string", status: typeof o === "string" ? 200 : o,
    json: async () => ({ state: o }) };
};
const view = (p) => ["error", "signin", "done", "approval"].find((id) => !p.get(id).hidden);
const popup = {};
const outcomes = [503, 404, "network", 401, 409, "allowed", "denied", "expired"];
for (const phase of ["load", "allow"]) {
  for (const outcome of outcomes) {
    const steps = [...(phase === "allow" ? ["pending"] : []), outcome];
    let calls = 0;
    const confirm = page(scripts.confirm, async () => reply(steps[calls++] ?? "unexpected"));
    confirm.listeners.message({ origin: "http://localhost", source: confirm.window.opener,
      data: { kind: "crew-embed-credential", credential: "test-only" } });
    await tick();
    if (phase === "allow") {
      confirm.get("allow").addEventListener = (_name, fn) => { confirm.allow = fn; };
      confirm.listeners.DOMContentLoaded();
      await confirm.allow();
    }
    const frame = page(scripts.frame, async () => { throw new Error("unexpected fetch"); });
    frame.get("allow").addEventListener = (_name, fn) => { frame.allow = fn; };
    frame.listeners.DOMContentLoaded();
    frame.allow();
    frame.listeners.message({ origin: "http://localhost", source: popup,
      data: confirm.window.answer });
    results.push({ phase, outcome, calls, state: confirm.window.answer.state,
      view: view(frame), title: frame.get("done-title").textContent ?? null });
  }
}
async function signedIn(fetch) {
  const frame = page(scripts.frame, fetch);
  for (const id of ["signin-button", "deny"]) {
    frame.get(id).addEventListener = (_name, fn) => { frame[id] = fn; };
  }
  frame.listeners.DOMContentLoaded();
  frame.signIn = async () => {
    frame["signin-button"]();
    frame.listeners.message({ origin: "http://localhost", source: popup,
      data: { kind: "crew-embed-code", code: "test-only" } });
    await tick();
  };
  await frame.signIn();
  return frame;
}
const frame = await signedIn(async (url) => {
  if (url.endsWith("/decision")) return { ok: false, status: 401 };
  return { ok: true, json: async () => url === "/embed/session"
    ? { credential: "test-only" } : { state: "pending" } };
});
await frame.deny();
const needsSignIn = !frame.get("signin").hidden;
const disabledAfterDeny = frame.get("allow").disabled && frame.get("deny").disabled;
await frame.signIn();
// The frame's own Deny meets a 409, or its first read finds the approval over.
const denied = [];
for (const reads of [["pending"], ["expired"]]) {
  const sent = reads.slice();
  let decisions = 0;
  const frame = await signedIn(async (url) => {
    if (url === "/embed/session") return { ok: true, json: async () => ({ credential: "test-only" }) };
    if (url.endsWith("/decision")) { decisions++; return reply(409); }
    return reply(sent.shift() ?? "unexpected");
  });
  if (reads[0] === "pending") await frame.deny();
  denied.push({ reads, decisions, left: sent.length, view: view(frame),
    title: frame.get("done-title").textContent ?? null,
    text: frame.get("done-text").textContent ?? null });
}
// An approval whose input the gateway cut: both pages say how much they show, and the
// confirm window keeps Allow off even once its wait is over.
const cut = { state: "pending", arguments: { input: "l", length: 6, truncated: true } };
const whole = { state: "pending", arguments: { input: "ls", length: 2, truncated: false } };
const truncated = {};
for (const [name, found] of [["cut", cut], ["whole", whole]]) {
  const confirm = page(scripts.confirm,
    async () => ({ ok: true, status: 200, json: async () => found }), true);
  confirm.listeners.message({ origin: "http://localhost", source: confirm.window.opener,
    data: { kind: "crew-embed-credential", credential: "test-only" } });
  await tick();
  const shown = await signedIn(async (url) => ({ ok: true, json: async () =>
    url === "/embed/session" ? { credential: "test-only" } : found }));
  truncated[name] = {
    allowDisabled: confirm.get("allow").disabled,
    tooLong: !confirm.get("too-long").hidden,
    confirmNote: confirm.get("arguments-note").hidden ? null : confirm.get("arguments-note").textContent,
    frameNote: shown.get("arguments-note").hidden ? null : shown.get("arguments-note").textContent,
    input: shown.get("arguments").textContent,
  };
}
// The embed page went away before Allow: nothing is posted, and the window still closes.
const orphanSteps = ["pending", "allowed"];
const orphan = page(scripts.confirm, async () => reply(orphanSteps.shift() ?? "unexpected"), true);
orphan.get("allow").addEventListener = (_name, fn) => { orphan.allow = fn; };
orphan.listeners.message({ origin: "http://localhost", source: orphan.window.opener,
  data: { kind: "crew-embed-credential", credential: "test-only" } });
await tick();
orphan.listeners.DOMContentLoaded();
orphan.window.opener = null;
let orphanError = null;
try { await orphan.allow(); } catch (error) { orphanError = String(error); }
const orphaned = { closes: orphan.window.closes, error: orphanError, left: orphanSteps.length };
// Model the browser's shared named-window registry across two frames.
const named = new Map();
const frames = [0, 1].map(() => {
  const opened = [];
  let exchanges = 0;
  const frame = page(scripts.frame, async (url) => {
    if (url === "/embed/session") exchanges++;
    return { ok: true, json: async () => url === "/embed/session"
      ? { credential: "test-only" } : { state: "pending" } };
  }, false, (_url, target) => {
    const win = target === "_blank" || !named.has(target)
      ? { posted: 0, postMessage() { this.posted++; } } : named.get(target);
    if (target !== "_blank") named.set(target, win);
    opened.push(win);
    return win;
  });
  for (const id of ["signin-button", "allow"]) {
    frame.get(id).addEventListener = (_name, fn) => { frame[id] = fn; };
  }
  frame.listeners.DOMContentLoaded();
  frame["signin-button"]();
  return { frame, opened, exchanges: () => exchanges };
});
const [a, b] = frames;
const code = { kind: "crew-embed-code", code: "test-only" };
b.frame.listeners.message({ origin: "http://localhost", source: a.opened[0], data: code });
await tick();
const foreignCodeIgnored = b.exchanges() === 0;
for (const entry of frames) {
  entry.frame.listeners.message({ origin: "http://localhost", source: entry.opened[0], data: code });
  await tick();
  entry.frame.allow();
}
const ready = { kind: "crew-embed-ready" };
b.frame.listeners.message({ origin: "http://localhost", source: a.opened[1], data: ready });
const foreignReadyIgnored = b.opened[1].posted === 0;
for (const entry of frames) {
  entry.frame.listeners.message({ origin: "http://localhost", source: entry.opened[1], data: ready });
}
const isolation = {
  separateSignIn: a.opened[0] !== b.opened[0], foreignCodeIgnored,
  ownCodesAccepted: frames.map((entry) => entry.exchanges()),
  separateConfirm: a.opened[1] !== b.opened[1], foreignReadyIgnored,
  ownReadyAccepted: frames.map((entry) => entry.opened[1].posted),
};
const gatewayOrigins = [];
for (const origin of ["http://localhost:7777", "http://localhost:7778", "http://evil.example",
                      "https://localhost:7777", "http://[::1]:7777", "http://kirocrew.localhost:7777"]) {
  const opened = [];
  const urls = [];
  let exchanges = 0;
  const frame = page(scripts.frame, async (url) => {
    if (url === "/embed/session") exchanges++;
    return { ok: true, json: async () => url === "/embed/session"
      ? { credential: "test-only" } : { state: "pending" } };
  }, false, (url) => {
    urls.push(url);
    const popup = { posted: 0, postMessage() { this.posted++; } };
    opened.push(popup);
    return popup;
  }, "http://127.0.0.1:7777");
  for (const id of ["signin-button", "allow"]) {
    frame.get(id).addEventListener = (_name, fn) => { frame[id] = fn; };
  }
  frame.listeners.DOMContentLoaded();
  frame["signin-button"]();
  frame.listeners.message({ origin, source: opened[0], data: code });
  await tick();
  frame.allow();
  frame.listeners.message({ origin, source: opened[1], data: ready });
  gatewayOrigins.push({ origin, exchanges, confirmPosts: opened[1].posted, signInUrl: urls[0] });
}
return { results, denied, truncated, orphaned, isolation, gatewayOrigins, recovery: {
  needsSignIn, disabledAfterDeny, pending: !frame.get("approval").hidden,
  allowDisabled: frame.get("allow").disabled, denyDisabled: frame.get("deny").disabled,
} };
"""

_SIGN_IN_DRIVER = r"""
async function run(answers, retry = false, gone = false, target = null) {
  const elements = new Map();
  const listeners = {};
  const calls = [];
  const posted = [];
  const targets = [];
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, { hidden: true, addEventListener() {} });
    return elements.get(id);
  };
  for (const id of ["give", "retry"]) {
    get(id).addEventListener = (_name, fn) => { listeners[id] = fn; };
  }
  const fetch = async (url, init) => {
    calls.push([url, init.method, init.credentials]);
    const status = answers.shift();
    // The embed page goes while the code is asked for.
    if (gone) win.opener = null;
    return { ok: status === 200, status, json: async () => ({ code: "test-only" }) };
  };
  const document = { getElementById: get,
    querySelector: () => target === null ? null : { content: target },
    addEventListener: (name, fn) => { listeners[name] = fn; } };
  const win = { opener: { postMessage: (data, target) => {
    posted.push(data.kind);
    targets.push(target);
  } }, close() {} };
  new Function("window", "document", "location", "fetch", SCRIPT)(
    win, document,
    new URL("http://localhost:7777/?approval=apr_" + "0".repeat(32)), fetch,
  );
  listeners.DOMContentLoaded();
  const view = () => ["ask", "signin", "error", "sent", "failed", "lost"].find((id) => !get(id).hidden);
  const before = { view: view(), calls: calls.length };
  await listeners.give();
  const first = view();
  if (retry) await listeners.retry();
  return { before, first, after: view(), calls, posted, targets };
}
return {
  signedOut: await run([401, 200], true),
  forbidden: await run([403]),
  gone: await run([404]),
  orphaned: await run([200], false, true),
  gatewayTargets: await Promise.all([
    null, "", "http://localhost:7777", "http://127.0.0.1:7777", "http://[::1]:7777",
    "http://kirocrew.localhost:7777",
  ].map(async (target) => ({ target, targets: (await run([200], false, false, target)).targets }))),
};
"""


@pytest.fixture(scope="module")
def page_scripts() -> dict[str, Any]:
    """Run the shipped scripts with fake DOM and fetch, without a gateway or timers, in
    ONE Node child for the module (testing conventions D8)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    drivers = {
        "answer": _ANSWER_DRIVER.replace(
            "SCRIPTS", json.dumps({"confirm": embed.page.CONFIRM_JS, "frame": embed.page.EMBED_JS})
        ),
        "sign_in": _SIGN_IN_DRIVER.replace("SCRIPT", json.dumps(embed.page.SIGN_IN_JS)),
    }
    script = "const results = {};\n"
    for name, driver in drivers.items():
        # Each driver in its own scope, awaited before the next starts.
        script += f"results[{json.dumps(name)}] = await (async () => {{\n{driver}\n}})();\n"
    script += "console.log(JSON.stringify(results));"
    out = subprocess.run(
        [node, "--input-type=module"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    return dict(json.loads(out.stdout))


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_each_frame_accepts_only_its_own_popups(page_scripts: dict[str, Any]) -> None:
    assert page_scripts["answer"]["isolation"] == {
        "separateSignIn": True,
        "foreignCodeIgnored": True,
        "ownCodesAccepted": [1, 1],
        "separateConfirm": True,
        "foreignReadyIgnored": True,
        "ownReadyAccepted": [1, 1],
    }


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_frame_sign_in_accepts_only_same_gateway_origins(page_scripts: dict[str, Any]) -> None:
    accepted = {
        "http://localhost:7777",
        "http://[::1]:7777",
        "http://kirocrew.localhost:7777",
    }
    for result in page_scripts["answer"]["gatewayOrigins"]:
        assert result["exchanges"] == int(result["origin"] in accepted), result


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_frame_confirm_still_requires_its_exact_origin(page_scripts: dict[str, Any]) -> None:
    for result in page_scripts["answer"]["gatewayOrigins"]:
        assert result["confirmPosts"] == 0, result


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_frame_sign_in_url_names_the_frame_origin(page_scripts: dict[str, Any]) -> None:
    for result in page_scripts["answer"]["gatewayOrigins"]:
        assert result["signInUrl"] == (
            "/embed/sign-in?approval=apr_" + "0" * 32 + "&from=http%3A%2F%2F127.0.0.1%3A7777"
        ), result


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_sign_in_code_uses_the_server_target(page_scripts: dict[str, Any]) -> None:
    for result in page_scripts["sign_in"]["gatewayTargets"]:
        assert result["targets"] == [result["target"] or "http://localhost:7777"], result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host", "from_", "holds", "target"),
    [
        ("localhost:7777", "http://127.0.0.1:7777", True, "http://127.0.0.1:7777"),
        ("localhost:7777", "http://127.0.0.1:7777", False, "http://localhost:7777"),
        ("localhost:7777", "http://[::1]:7777", True, "http://[::1]:7777"),
        ("localhost:7777", "http://127.0.0.1:7778", True, "http://localhost:7777"),
        ("localhost:7777", "https://127.0.0.1:7777", True, "http://localhost:7777"),
        ("localhost:7777", "http://evil.example", True, "http://localhost:7777"),
        ("localhost:7777", "http://127.0.0.1:7777/x", True, "http://localhost:7777"),
        ("localhost:7777", "http://u@127.0.0.1:7777", True, "http://localhost:7777"),
        ("localhost:7777", None, True, "http://localhost:7777"),
        ("localhost:7777", "http://localhost:7777", False, "http://localhost:7777"),
        ("crew.example.com", "http://127.0.0.1:7777", True, "http://crew.example.com"),
        (
            "localhost:7777",
            'http://127.0.0.1:7777/"><script>alert(1)</script>',
            True,
            "http://localhost:7777",
        ),
        ("localhost:7777", "http://127.0.0.1:7777?q=x", True, "http://localhost:7777"),
        ("localhost:7777", "http://127.0.0.1:7777#x", True, "http://localhost:7777"),
        ("localhost:7777", "http://127.0.0.1:7777/", True, "http://localhost:7777"),
    ],
)
async def test_sign_in_page_chooses_a_gateway_target(
    client, monkeypatch, host, from_, holds, target
):
    def coverage(state):
        assert state is client.app["state"]
        return holds

    from kiro_crew.dashboard import server

    monkeypatch.setattr(server, "_holds_every_loopback_family", coverage)
    response = await client.get(
        embed.SIGN_IN_PATH,
        params={} if from_ is None else {"from": from_},
        headers={"Host": host},
    )
    assert response.status == 200
    text = await response.text()
    assert f'<meta name="crew-embed-target" content="{html.escape(target, quote=True)}">' in text
    assert "<script>alert(1)</script>" not in text


_ENDED = "This approval ended"
_NOT_WAITING = "This approval is no longer waiting"


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_confirm_failures_do_not_claim_the_approval_was_answered(
    page_scripts: dict[str, Any],
) -> None:
    output = page_scripts["answer"]
    assert output["recovery"] == {
        "needsSignIn": True,
        "disabledAfterDeny": True,
        "pending": True,
        "allowDisabled": False,
        "denyDisabled": False,
    }
    results = output["results"]
    # Two paths, eight outcomes each: a short list would hide a path that never answered.
    assert len(results) == 16, results
    for result in results:
        outcome, phase = result["outcome"], result["phase"]
        # Every step the fake fetch had was read, and no more: a 409 reads nothing again.
        assert result["calls"] == (2 if phase == "allow" else 1), result
        if outcome == 409 and phase == "allow":
            state = "conflict"
        elif outcome in (503, 404, "network", 409):
            state = "error"
        elif outcome == 401:
            state = "signin"
        else:
            state = outcome
        view = {"error": "error", "signin": "signin"}.get(state, "done")
        assert (result["state"], result["view"]) == (state, view), result
        if state == "expired":
            assert result["title"] == _ENDED, result
        elif state == "conflict":
            assert result["title"] == _NOT_WAITING, result
    denied = {json.dumps(row.pop("reads")): row for row in output["denied"]}
    conflict = {"title": _NOT_WAITING, "text": "Someone answered it, or it ended."}
    ended = {"title": _ENDED, "text": "No one answered it in time, or its turn stopped."}
    assert denied == {
        '["pending"]': {"decisions": 1, "left": 0, "view": "done", **conflict},
        '["expired"]': {"decisions": 0, "left": 0, "view": "done", **ended},
    }


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_cut_arguments_are_marked_and_their_allow_stays_off(page_scripts: dict[str, Any]) -> None:
    shown = page_scripts["answer"]["truncated"]
    note = "Shows 1 of 6 characters."
    assert shown["cut"] == {
        "allowDisabled": True,
        "tooLong": True,
        "confirmNote": note,
        "frameNote": note,
        "input": "l",
    }
    # The same window with the whole input arms Allow and marks nothing.
    assert shown["whole"] == {
        "allowDisabled": False,
        "tooLong": False,
        "confirmNote": None,
        "frameNote": None,
        "input": "ls",
    }


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_the_confirm_window_closes_after_allow_when_its_opener_is_gone(
    page_scripts: dict[str, Any],
) -> None:
    assert page_scripts["answer"]["orphaned"] == {"closes": 1, "error": None, "left": 0}


@pytest_asyncio.fixture
async def frame(client):
    """The embed page's origin, as its own requests carry it."""
    return str(client.make_url("/")).rstrip("/")


def _page(origin: str, credential: str = "") -> dict[str, str]:
    sent = {"Origin": origin, **JSON}
    if credential:
        sent[embed.HEADER] = credential
    return sent


async def _signed_in(client, origin: str, approval_id: str) -> str:
    """The embed credential the frame holds after the owner signs it in."""
    given = await client.post(
        embed.SIGN_IN_PATH,
        json={"approval": approval_id},
        headers={**AS_OWNER, "Origin": origin},
    )
    assert given.status == 200, await given.text()
    code = (await given.json())["code"]
    traded = await client.post(embed.SESSION_PATH, json={"code": code}, headers=_page(origin))
    assert traded.status == 200, await traded.text()
    return str((await traded.json())["credential"])


async def _decide(client, origin: str, approval_id: str, credential: str, decision: str):
    response = await client.post(
        f"/v1/crew/approvals/{approval_id}/decision",
        json={"decision": decision},
        headers=_page(origin, credential),
    )
    return response, await response.json()


def owners_request_id(client, approval_id: str) -> str:
    """The engine's own id of the request the approval *approval_id* names."""
    from kiro_crew.dashboard.crew_api_approvals import gateway_approval_index

    return str(gateway_approval_index(client.state)._records[approval_id]["request_id"])


async def _owners(client, approval_id: str) -> dict[str, Any]:
    read = await client.get(f"{OWNER_ROUTE}/{approval_id}", headers=AS_OWNER)
    return dict(await read.json())


@pytest.mark.asyncio
async def test_the_owner_signs_the_frame_in_and_it_answers_its_conversations_approval(
    client, frame
) -> None:
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        given = await client.post(
            embed.SIGN_IN_PATH,
            json={"approval": approval_id},
            headers={**AS_OWNER, "Origin": frame},
        )
        body = await given.json()
        assert (given.status, body["expires_in"]) == (200, embed.CODE_SECS)
        traded = await client.post(
            embed.SESSION_PATH, json={"code": body["code"]}, headers=_page(frame)
        )
        session = await traded.json()
        assert traded.status == 200 and session["credential"]
        # No cookie: a loopback host's cookie reaches every port of it, an app's too.
        assert "Set-Cookie" not in traded.headers
        assert traded.headers["Cache-Control"] == "no-store"

        read = await client.get(
            embed.APPROVAL_PATH,
            params={"id": approval_id},
            headers={embed.HEADER: session["credential"]},
        )
        shown = await read.json()
        assert read.status == 200, shown
        assert (shown["state"], shown["tool"], shown["app"]) == (
            "pending",
            "shell",
            f"Notely <{GRANT}>",
        )
        assert shown["arguments"] == {"input": "ls", "length": 2, "truncated": False}

        response, answered = await _decide(
            client, frame, approval_id, session["credential"], "allow"
        )
        assert response.status == 200, answered
        _valid("Approval", answered)
        assert (answered["state"], answered["decided_by"]) == ("allowed", {"kind": "owner"})
        assert answered["conversation"] == session["conversation"]
        assert future.done() and future.result() == "approved"
        owners = await _owners(client, approval_id)
        assert owners["decided_by"]["via"] == "embed"
        # The decision record names the owner who answered, not the gateway.
        decision = decisions_for(client.state).get(
            approval_decision_id(owners["conversation"], owners_request_id(client, approval_id))
        )
        assert decision is not None and decision.settled_by != "host", decision
        assert decision.responder is not None and decision.responder.subject == OWNER
        # The first answer wins.
        again, refused = await _decide(client, frame, approval_id, session["credential"], "deny")
        assert (again.status, refused["error"]["code"]) == (409, "approval_already_resolved")
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_a_cookie_carries_no_credential(client, frame) -> None:
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, approval_id)
        response = await client.post(
            f"/v1/crew/approvals/{approval_id}/decision",
            json={"decision": "deny"},
            headers=_page(frame),
            cookies={"crew_embed": credential},
        )
        assert response.status == 401, await response.text()
        assert not future.done()
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_an_unreadable_grant_record_is_503_not_500(client, frame, grants) -> None:
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, approval_id)
        grants.active_now.side_effect = ValueError("a damaged record")
        response, refused = await _decide(client, frame, approval_id, credential, "allow")
        assert (response.status, refused["error"]["code"]) == (503, "instance_unavailable")
        read = await client.get(
            embed.APPROVAL_PATH, params={"id": approval_id}, headers={embed.HEADER: credential}
        )
        assert read.status == 503
        assert not future.done()
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_a_code_works_once_and_a_credential_ends_after_fifteen_minutes(
    client, frame, monkeypatch
) -> None:
    now = [1_000_000.0]
    client.app[embed.STORE_KEY].clock = lambda: now[0]
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        given = await client.post(
            embed.SIGN_IN_PATH,
            json={"approval": approval_id},
            headers={**AS_OWNER, "Origin": frame},
        )
        code = (await given.json())["code"]
        first = await client.post(embed.SESSION_PATH, json={"code": code}, headers=_page(frame))
        credential = (await first.json())["credential"]
        second = await client.post(embed.SESSION_PATH, json={"code": code}, headers=_page(frame))
        assert second.status == 401

        now[0] += embed.CREDENTIAL_SECS
        response, refused = await _decide(client, frame, approval_id, credential, "allow")
        assert (response.status, refused["error"]["code"]) == (401, "invalid_token")
        assert not future.done()

        stale = await client.post(
            embed.SIGN_IN_PATH,
            json={"approval": approval_id},
            headers={**AS_OWNER, "Origin": frame},
        )
        stale_code = (await stale.json())["code"]
        now[0] += embed.CODE_SECS
        late = await client.post(
            embed.SESSION_PATH, json={"code": stale_code}, headers=_page(frame)
        )
        assert late.status == 401
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_the_credential_answers_nothing_once_its_grant_stops_working(
    client, frame, grants
) -> None:
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, approval_id)
        grants.active_now.return_value = False
        response, refused = await _decide(client, frame, approval_id, credential, "allow")
        assert (response.status, refused["error"]["code"]) == (401, "token_revoked")
        read = await client.get(
            embed.APPROVAL_PATH, params={"id": approval_id}, headers={embed.HEADER: credential}
        )
        assert read.status == 401
        assert not future.done()
    finally:
        await held.end()


@pytest.fixture
def real_grant(tmp_path, grants, monkeypatch) -> tuple[la.LocalAuthorization, str]:
    """A grant in a real grant store, which the embed routes' grant checks read: the
    mock store answers them from it."""
    monkeypatch.setattr(la, "sel", lambda: Mock(spec=["log_api_access"]))
    clock = Clock()
    real = la.LocalAuthorization(tmp_path / "real-grants" / "state.json", b"k" * 32, clock)
    grant_id = str(_tokens(real, clock)["grant_id"])
    grants.active_now.side_effect = lambda _grant_id: real.active_now(grant_id)
    grants.stopped_in_memory.side_effect = lambda _grant_id: real.stopped_in_memory(grant_id)
    return real, grant_id


@pytest.mark.parametrize("stop", ["pause", "app-off"])
@pytest.mark.asyncio
async def test_a_paused_grant_answers_nothing_and_signs_no_frame_in(
    client, frame, real_grant, monkeypatch, stop
) -> None:
    real, grant_id = real_grant
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, approval_id)
        if stop == "pause":
            assert real.update(grant_id, pause=True, bots=None, caller=OWNER) is not None
        else:
            # An installed App that is turned off, as app token auth sees it.
            monkeypatch.setattr(la, "_app_off", lambda grant: True)
        response, refused = await _decide(client, frame, approval_id, credential, "allow")
        assert (response.status, refused["error"]["code"]) == (401, "token_revoked")
        read = await client.get(
            embed.APPROVAL_PATH, params={"id": approval_id}, headers={embed.HEADER: credential}
        )
        assert read.status == 401
        given = await client.post(
            embed.SIGN_IN_PATH,
            json={"approval": approval_id},
            headers={**AS_OWNER, "Origin": frame},
        )
        assert given.status == 404
        assert not future.done()
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_a_pause_that_lands_while_the_answer_reads_its_record_is_refused(
    client, frame, real_grant, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_approvals

    real, grant_id = real_grant
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, approval_id)
        original = crew_api_approvals._file_step

        async def pausing(step, what: str) -> bool:
            # The owner pauses the grant after the route's grant check, while answer()
            # reads the approval record.
            if what == "read":
                real.update(grant_id, pause=True, bots=None, caller=OWNER)
            return await original(step, what)

        monkeypatch.setattr(crew_api_approvals, "_file_step", pausing)
        response, refused = await _decide(client, frame, approval_id, credential, "allow")
        assert (response.status, refused["error"]["code"]) == (401, "token_revoked")
        assert not future.done()
        monkeypatch.setattr(crew_api_approvals, "_file_step", original)
        assert (await _owners(client, approval_id))["state"] == "pending"
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_cut_arguments_are_served_as_cut_and_only_deny_answers_them(
    client, frame, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_approvals

    monkeypatch.setattr(crew_api_approvals, "PENDING_ARGUMENTS_MAX", 1)
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP, tool_input="ls -la")
    try:
        credential = await _signed_in(client, frame, approval_id)
        read = await client.get(
            embed.APPROVAL_PATH, params={"id": approval_id}, headers={embed.HEADER: credential}
        )
        assert (await read.json())["arguments"] == {"input": "l", "length": 6, "truncated": True}
        response, refused = await _decide(client, frame, approval_id, credential, "allow")
        assert (response.status, refused["error"]["code"]) == (403, "approval_requires_dashboard")
        assert not future.done()
        response, answered = await _decide(client, frame, approval_id, credential, "deny")
        assert (response.status, answered["state"]) == (200, "denied"), answered
        assert future.done()
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_allow_on_an_ended_approval_whose_input_its_ending_cut_is_a_conflict(
    client, frame, monkeypatch
) -> None:
    from kiro_crew.dashboard import crew_api_approvals

    # The ending keeps one character of the input, so the ended record reads as cut.
    monkeypatch.setattr(crew_api_approvals, "ARGUMENTS_MAX", 1)
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP, tool_input="ls -la")
    try:
        credential = await _signed_in(client, frame, approval_id)
        response, answered = await _decide(client, frame, approval_id, credential, "deny")
        assert (response.status, answered["state"]) == (200, "denied"), answered
        read = await client.get(
            embed.APPROVAL_PATH, params={"id": approval_id}, headers={embed.HEADER: credential}
        )
        assert (await read.json())["arguments"]["truncated"] is True
        response, refused = await _decide(client, frame, approval_id, credential, "allow")
        assert (response.status, refused["error"]["code"]) == (409, "approval_already_resolved")
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_the_credential_answers_only_its_own_conversation(client, frame) -> None:
    held = _Held(client)
    _mine, mine_id, _future = await _waiting(client, held, AS_APP)
    _theirs, their_id, theirs = await _waiting(client, held, AS_OTHER_APP)
    _again, second_id, second = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, mine_id)
        for other in (their_id, second_id):
            response, refused = await _decide(client, frame, other, credential, "allow")
            assert (response.status, refused["error"]["code"]) == (404, "not_found")
            read = await client.get(
                embed.APPROVAL_PATH, params={"id": other}, headers={embed.HEADER: credential}
            )
            assert read.status == 404
        assert not theirs.done() and not second.done()
    finally:
        await held.end()


@pytest.mark.parametrize(
    ("caller", "code"),
    [
        (AS_OWNER, "approval_requires_first_party"),
        (AS_APP, "approval_requires_first_party"),
        ({"X-Test-User": "a-teammate"}, "approval_requires_first_party"),
    ],
    ids=["the-owner", "an-app", "a-teammate"],
)
@pytest.mark.asyncio
async def test_no_caller_but_the_embed_credential_answers(client, frame, caller, code) -> None:
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, approval_id)
        # Even with the embed credential beside it: the request is someone else's.
        response = await client.post(
            f"/v1/crew/approvals/{approval_id}/decision",
            json={"decision": "allow"},
            headers={**caller, **_page(frame, credential)},
        )
        body = await response.json()
        assert (response.status, body["error"]["code"]) == (403, code), body
        assert not future.done()
        assert (await _owners(client, approval_id))["state"] == "pending"
    finally:
        await held.end()


@pytest.mark.parametrize(
    "origin",
    ["http://127.0.0.1:1", "https://notely.example", None],
    ids=["another-port", "another-site", "no-origin"],
)
@pytest.mark.asyncio
async def test_a_page_on_another_origin_cannot_use_the_credential(client, frame, origin) -> None:
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, approval_id)
        sent = {embed.HEADER: credential, **JSON}
        if origin is not None:
            sent["Origin"] = origin
        response = await client.post(
            f"/v1/crew/approvals/{approval_id}/decision", json={"decision": "allow"}, headers=sent
        )
        assert response.status == 403
        traded = await client.post(embed.SESSION_PATH, json={"code": "x"}, headers=sent)
        assert traded.status == 403
        assert not future.done()
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_only_json_answers_are_taken(client, frame) -> None:
    held = _Held(client)
    _mine, approval_id, future = await _waiting(client, held, AS_APP)
    try:
        credential = await _signed_in(client, frame, approval_id)
        for body, content_type in (
            ('{"decision": "allow"}', "text/plain"),
            ('{"decision": "maybe"}', "application/json"),
            ('{"decision": "allow", "scope": "always"}', "application/json"),
        ):
            response = await client.post(
                f"/v1/crew/approvals/{approval_id}/decision",
                data=body,
                headers={**_page(frame, credential), "Content-Type": content_type},
            )
            assert response.status == 400, body
        assert not future.done()
    finally:
        await held.end()


@pytest.mark.parametrize(
    "caller",
    [AS_APP, {"X-Test-User": "a-teammate"}, {}],
    ids=["an-app", "a-teammate", "nobody"],
)
@pytest.mark.asyncio
async def test_only_the_host_owner_signs_the_frame_in(client, frame, caller) -> None:
    held = _Held(client)
    _mine, approval_id, _future = await _waiting(client, held, AS_APP)
    try:
        given = await client.post(
            embed.SIGN_IN_PATH, json={"approval": approval_id}, headers={**caller, "Origin": frame}
        )
        assert given.status == 403
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_the_owners_own_turn_has_no_frame_to_sign_in(client, frame) -> None:
    held = _Held(client)
    _mine, approval_id, _future = await _waiting(client, held, AS_OWNER, OWNERS_ASK)
    try:
        given = await client.post(
            embed.SIGN_IN_PATH,
            json={"approval": approval_id},
            headers={**AS_OWNER, "Origin": frame},
        )
        assert given.status == 404
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_the_pages_say_who_may_frame_them_and_the_sign_in_window_reads_nothing(
    client, frame, grants
) -> None:
    framed = await client.get(embed.PAGE_PATH)
    policy = framed.headers["Content-Security-Policy"]
    assert framed.status == 200 and "script-src 'self'" in policy
    assert f"frame-ancestors {embed.FRAME_ANCESTORS}" in policy
    # An installed app on its own web origin and a kirocrew.localhost page may frame it.
    assert "http://*.apps.localhost:*" in policy and "http://kirocrew.localhost:*" in policy
    assert framed.headers["Cache-Control"] == "no-store"
    confirm = await client.get(embed.CONFIRM_PATH)
    assert confirm.status == 200
    assert "frame-ancestors 'none'" in confirm.headers["Content-Security-Policy"]
    for asset, content_type in (
        ("/embed/embed.js", "text/javascript"),
        ("/embed/sign-in.js", "text/javascript"),
        ("/embed/confirm.js", "text/javascript"),
        ("/embed/embed.css", "text/css"),
    ):
        served = await client.get(asset)
        assert (served.status, served.content_type) == (200, content_type)

    grants.grant.side_effect = lambda grant_id: {"client_name": "<script>x</script>"}
    held = _Held(client)
    _mine, approval_id, _future = await _waiting(client, held, AS_APP)
    try:
        # The sign-in window is static and open: no caller needed, nothing read.
        page = await client.get(embed.SIGN_IN_PATH, params={"approval": approval_id})
        text = await page.text()
        assert page.status == 200
        assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
        assert page.headers["Cache-Control"] == "no-store"
        assert '<script src="/embed/sign-in.js" defer></script>' in text
        assert "<script>x</script>" not in text and "shell" not in text
        assert "Let this page show you its tool approvals" in text
    finally:
        await held.end()


@pytest.mark.xdist_group(name="node_child_crew_api_embed")
def test_the_sign_in_window_asks_for_the_dashboard_sign_in_when_its_post_is_refused(
    page_scripts: dict[str, Any],
) -> None:
    """The shipped sign-in script reads nothing until Allow; a 401 or 403 from
    ``POST /embed/sign-in`` asks the owner to sign in, and Try again posts once more."""
    output = page_scripts["sign_in"]
    post = ["/embed/sign-in", "POST", "same-origin"]
    signed_out = output["signedOut"]
    assert signed_out["before"] == {"view": "ask", "calls": 0}
    assert (signed_out["first"], signed_out["after"]) == ("signin", "sent")
    assert signed_out["calls"] == [post, post]
    assert signed_out["posted"] == ["crew-embed-code"]
    forbidden = output["forbidden"]
    assert (forbidden["first"], forbidden["calls"], forbidden["posted"]) == ("signin", [post], [])
    gone = output["gone"]
    assert (gone["first"], gone["calls"], gone["posted"]) == ("failed", [post], [])
    # The embed page went while the code was asked for: nothing posted, and it says so.
    orphaned = output["orphaned"]
    assert (orphaned["first"], orphaned["calls"], orphaned["posted"]) == ("lost", [post], [])


@pytest.mark.asyncio
async def test_the_read_needs_the_credential(client) -> None:
    read = await client.get(embed.APPROVAL_PATH, params={"id": "apr_" + "0" * 32})
    assert read.status == 401
    read = await client.get(
        embed.APPROVAL_PATH, params={"id": "apr_" + "0" * 32}, headers={embed.HEADER: "made-up"}
    )
    assert read.status == 401


@pytest.mark.asyncio
async def test_a_refusal_writes_a_denied_audit_row_without_the_credential(client, frame) -> None:
    """Token auth does not judge these routes, so each refusal audits itself."""
    approval_id = "apr_" + "0" * 32
    response, body = await _decide(client, frame, approval_id, "made-up-credential", "allow")
    assert (response.status, body["error"]["code"]) == (401, "invalid_token")
    traded = await client.post(
        embed.SESSION_PATH, json={"code": "made-up-code"}, headers=_page(frame)
    )
    assert traded.status == 401
    read = await client.get(
        embed.APPROVAL_PATH, params={"id": approval_id}, headers=_page(frame, "made-up-credential")
    )
    assert read.status == 401
    rows = [
        call.kwargs
        for call in client.audit.log_api_access.call_args_list
        if call.kwargs["operation"].startswith(("crew_api.approvals.embed", "crew_api.embed."))
    ]
    assert [(r["operation"], r["outcome"], r["error"], r["caller"]) for r in rows] == [
        ("crew_api.approvals.embed_decide", "denied", "invalid_token", "unknown"),
        ("crew_api.embed.session", "denied", "invalid_code", "unknown"),
        ("crew_api.embed.approval", "denied", "invalid_token", "unknown"),
    ]
    assert rows[0]["resources"] == f"approval={approval_id}"
    assert "made-up" not in repr(rows)


@pytest.mark.asyncio
async def test_a_credential_or_code_that_is_not_utf8_is_refused_and_audited(client, frame) -> None:
    """A raw 0xFF header byte or a lone-surrogate JSON escape is a wrong value, not a 500."""
    approval_id = "apr_" + "0" * 32

    async def send(line: str, credential: bytes, body: bytes = b"") -> tuple[bytes, dict[str, Any]]:
        # Raw bytes: aiohttp's client cannot send a header that is not UTF-8.
        head = f"{line} HTTP/1.1\r\nHost: {frame.removeprefix('http://')}\r\nOrigin: {frame}\r\n"
        head += f"Connection: close\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
        reader, writer = await asyncio.open_connection(client.host, client.port)
        try:
            writer.write(head.encode() + credential + b"\r\n" + body)
            answer, _, sent = (await reader.read()).partition(b"\r\n\r\n")
        finally:
            writer.close()
            await writer.wait_closed()
        return answer.split(b" ", 2)[1], json.loads(sent)

    credential = f"{embed.HEADER}: a".encode() + b"\xffb\r\n"
    decision = f"POST /v1/crew/approvals/{approval_id}/decision"
    sent = send(decision, credential, b'{"decision": "allow"}')
    status, body = await finished(sent, "the decision's refusal")
    assert (status, body["error"]["code"]) == (b"401", "invalid_token")
    sent = send(f"GET {embed.APPROVAL_PATH}?id={approval_id}", credential)
    status, body = await finished(sent, "the read's refusal")
    assert (status, body["code"]) == (b"401", "invalid_token")
    sent = send(f"POST {embed.SESSION_PATH}", b"", rb'{"code": "\ud800"}')
    status, body = await finished(sent, "the code's refusal")
    assert (status, body["code"]) == (b"401", "invalid_code")
    rows = [call.kwargs for call in client.audit.log_api_access.call_args_list]
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("crew_api.approvals.embed_decide", "denied", "invalid_token"),
        ("crew_api.embed.approval", "denied", "invalid_token"),
        ("crew_api.embed.session", "denied", "invalid_code"),
    ]


# -- through token auth ---------------------------------------------------------------

DECISION = f"/v1/crew/approvals/apr_{'0123456789abcdef' * 2}/decision"


@pytest.mark.asyncio
async def test_token_auth_lets_only_an_embed_credential_through_with_no_bearer(
    store, clock, audit
) -> None:
    resp, _request, ran = await _send(path=DECISION, method="POST", headers={embed.HEADER: "x"})
    assert ran is True
    # Nothing to carry, or a cookie of that name: the token gate answers.
    for carried in ({}, {"cookies": {"crew_embed": "x"}}):
        resp, _request, ran = await _send(path=DECISION, method="POST", **carried)
        assert (resp.status, ran) == (401, False), carried
    # An internal caller's secret beside it: the token gate judges it.
    request_fields = {"headers": {embed.HEADER: "x", "X-Internal-Secret": "wrong"}}
    resp, _request, ran = await _send(path=DECISION, method="POST", **request_fields)
    assert ran is False


@pytest.mark.asyncio
async def test_token_auth_refuses_an_app_credential_on_the_decision(store, clock, audit) -> None:
    token = _grant(store, clock, scope="conversations:read responses:write")["access_token"]
    headers = {**_bearer(token), embed.HEADER: "x"}
    resp, _request, ran = await _send(path=DECISION, method="POST", headers=headers)
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "approval_requires_first_party")


def test_the_bypass_reads_only_the_decision_route() -> None:
    def request(path: str, method: str = "POST", **headers: str) -> Any:
        fake = Mock()
        fake.method = method
        fake.headers = headers
        fake.cookies = {}
        return fake, path

    for fake, path in (
        request(DECISION, **{embed.HEADER: "x"}),
        request(DECISION.replace("apr_", "x"), **{embed.HEADER: "x"}),
    ):
        assert is_embed_decision_request(path, fake)
    for fake, path in (
        request(DECISION, "GET", **{embed.HEADER: "x"}),
        request(DECISION + "/more", **{embed.HEADER: "x"}),
        request("/v1/crew/owner/approvals/apr_x/decision", **{embed.HEADER: "x"}),
        request(DECISION, **{embed.HEADER: "x", "Authorization": "Bearer y"}),
        request(DECISION),
    ):
        assert not is_embed_decision_request(path, fake)
