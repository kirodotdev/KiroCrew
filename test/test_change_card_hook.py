"""The ``hook.create`` card: an agent proposes a hook, only the person's press creates it.

The catalog half (params, preview, plan) is pure. The end-to-end half runs the
REAL card routes, the REAL card hook, the REAL ``request-hook`` agent route and the
REAL Hooks create route over a store in a temporary data home.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import in_dashboard_turn

from kiro_crew import change_card_catalog as catalog
from kiro_crew import hook_scope
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import hooks_scripts, request_hook
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.hooks import ScriptHookStore
from kiro_crew.testing.links import make_dir_link

KIND = "hook.create"
SLOT = "chat-1"
SK = f"dashboard:{SLOT}"
# Resolved the way the store saves a folder, so the same value holds on Windows.
REPO = os.path.realpath("/work/repo")
GUARD = "grep -q 'git checkout' && exit 2 || exit 0"
BLOCK = "No git checkout here: read files with git show instead."
# A guard that prints BLOCK to stderr before it stops a call.
SAYS = f"""grep -q 'git checkout' && {{ echo "{BLOCK}" >&2; exit 2; }} || exit 0"""
DOES = "Stops git checkout in /work/repo"


def _params(**over: Any) -> dict[str, Any]:
    base = {
        "name": "No git checkout in the live checkout",
        "does": DOES,
        "matcher": "execute_bash",
        "command": GUARD,
        "offer_bot": "m-1",
        "offer_folder": REPO,
        "scope_bot": "m-1",
        "scope_folder": "",
    }
    return {**base, **over}


def _preview(params: dict[str, Any], bot_name: str | None = "Ray Bot") -> dict[str, Any]:
    p = catalog.validate_params(KIND, params)
    return catalog.build_preview(KIND, p, {"bot_name": bot_name}, {})


# ── catalog ──


@pytest.mark.parametrize(
    "over",
    [
        {"matcher": "Every tool call"},  # tool names hold no spaces
        {"command": "echo hi \nexit 0"},  # an invisible space at a line's end
        {"offer_folder": os.path.join(REPO, "..", "repo")},  # not resolved as the store saves it
        {"command": "echo hi\u202e"},  # a bidirectional override
        {"command": "echo hi\u200b"},  # a zero-width space
        {"command": "echo hi\r"},
        {"name": "x\x00"},
        {"command": "echo hi "},  # the create route would trim it
        {"command": "cafe\u0301"},  # the create route would NFC it
        {"command": ""},
        {"scope_bot": "m-2"},  # not the bot the card offers
        {"scope_folder": os.path.realpath("/elsewhere")},  # not the folder the card offers
        {"offer_folder": "relative"},
    ],
)
def test_text_the_card_cannot_show_as_stored_is_refused(over):
    with pytest.raises(catalog.CardCatalogError):
        catalog.validate_params(KIND, _params(**over))


def test_the_kind_is_raised_only_through_propose_hook():
    assert KIND not in {k["id"] for k in catalog.list_kinds()}


def test_propose_change_for_a_hook_names_propose_hook(tmp_path, monkeypatch):
    state = _State(tmp_path)

    async def go(c):
        r = await c.post(
            "/api/cards/agent/propose",
            json={"kind": KIND, "params": _params()},
            headers=AGENT,
        )
        return r.status, await r.json()

    status, body = _run(state, go, monkeypatch)
    assert (status, body["code"]) == (403, "use_propose_hook")
    assert "propose_hook" in body["error"]
    assert state._hook_store.list_all() == []


def test_preview_shows_the_whole_command_and_plans_the_card_create():
    long_script = "\n".join(f"echo line {i}" for i in range(80))
    preview = _preview(_params(command=long_script))
    rows = {c.get("field"): c for c in preview["changes"]}
    assert rows["hook_command"]["after"] == long_script
    assert rows["hook_matcher"]["after"] == "execute_bash"
    assert preview["risk"] == "code_exec"
    body = preview["apply"][0]["body"]
    assert preview["apply"][0]["method"] == "POST" and preview["apply"][0]["path"] == "/api/hooks"
    assert body["command"] == long_script and "from_card" not in body
    assert (body["scope_bot"], body["scope_folder"]) == ("m-1", "")
    assert "Ray Bot and its tasks" in preview["title"]


@pytest.mark.parametrize(
    "does",
    [
        "",
        "   ",
        "No git checkout in the live checkout",  # the name again
        "no git checkout, in the live checkout!",  # the name again, other spelling
        "Stops git checkout. Also stops git reset.",  # two sentences
        "停止 git checkout。也停止 git reset。",  # two sentences, CJK stops
        "Stops git checkout\nin /work/repo",
        "x" * 201,
    ],
)
def test_a_does_line_that_does_not_say_what_the_hook_does_is_refused(does):
    with pytest.raises(catalog.CardCatalogError):
        catalog.validate_params(KIND, _params(does=does))
    with pytest.raises(catalog.CardCatalogError):
        catalog.validate_params(KIND, {k: v for k, v in _params().items() if k != "does"})


def test_the_does_row_sits_above_the_command_and_is_not_stored():
    preview = _preview(_params())
    fields = [c.get("field") for c in preview["changes"]]
    assert fields == [
        "hook_matcher",
        "hook_does",
        "hook_effect",
        "hook_command",
        "hook_scope_offer",
    ]
    assert preview["changes"][1] == {"field": "hook_does", "label": "Does", "after": DOES}
    # What happens when it matches is the system's, from the event, never agent text.
    assert preview["changes"][2] == {
        "field": "hook_effect",
        "label": "What it does",
        "after": "can_stop",
    }
    assert "does" not in preview["apply"][0]["body"]


def test_every_chat_is_both_ticks_off():
    preview = _preview(_params(scope_bot="", scope_folder=""))
    assert preview["title"].endswith("runs in all chats")
    assert preview["apply"][0]["body"]["scope_bot"] == ""


def test_a_card_for_a_deleted_bot_is_refused():
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview(_params(), bot_name=None)
    assert exc.value.code == "bot_deleted"


def test_the_cards_undo_deletes_the_hook_it_made():
    """Undo deletes the hook the create returned, through the Hooks tab's own route."""
    p = catalog.validate_params(KIND, _params())
    assert "undo_unavailable_reason" not in _preview(_params())
    created = {"id": "x1", "name": "n", "command": GUARD}
    evidence = catalog.extract_evidence(KIND, "apply", 0, {"ok": True, "hook": created})
    plan, reason = catalog.build_undo(KIND, p, {}, [evidence], 1)
    assert reason is None
    assert plan == [{"method": "DELETE", "path": "/api/hooks/x1", "body": None}]
    assert ("DELETE", "/api/hooks/{hook_id}") in catalog.HOOKED_ROUTES


def test_the_create_route_is_hooked_but_writes_no_memory_line():
    assert ("POST", "/api/hooks") in catalog.HOOKED_ROUTES
    assert ("POST", "/api/hooks") not in catalog.MEMORY_ROUTES


# ── end to end ──


class _State:
    owner_id = ""

    def __init__(self, home: Path) -> None:
        self._slots: dict[str, _ChatSlot] = {SLOT: in_dashboard_turn(_ChatSlot(SLOT))}
        self._change_card_store = CardStore(None)
        self._hook_store = ScriptHookStore(home)
        self._tags: list[Any] = []
        self.conversation_log = None
        self.push_slots_update = MagicMock()

    def get_slot(self, name: str):
        return self._slots.get(name)

    async def deliver_ws_owners(self, kind: str, payload: dict[str, Any]) -> int:
        return 1

    def broadcast_ws(self, kind: str, payload: dict[str, Any]) -> None:
        return None


@web.middleware
async def _fake_auth(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    if request.headers.get("X-Test-Auth") == "internal":
        request["internal_auth"] = True
        request["peer_verified"] = True
    return await handler(request)


def _run(state: _State, fn, monkeypatch, folder: str = REPO):
    monkeypatch.setattr(request_hook, "_offered_scope", lambda sk: ("m-1", folder))
    monkeypatch.setattr(request_hook, "_bot_label", lambda member_id: "Ray Bot")

    async def main():
        app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
        app["state"] = state
        routes.register_change_card_routes(app)
        app.router.add_post(
            "/api/cards/agent/request-hook", request_hook.api_cards_agent_request_hook
        )
        app.router.add_post("/api/hooks", hooks_scripts.api_hooks_create)
        app.router.add_delete("/api/hooks/{hook_id}", hooks_scripts.api_hook_detail)
        async with TestClient(TestServer(app)) as client:
            out = await fn(client)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return out

    return asyncio.run(main())


AGENT = {"X-Test-Auth": "internal", "X-Session-Key": SK}
ASK = {
    "name": "No git checkout in the live checkout",
    "does": DOES,
    "matcher": "execute_bash",
    "command": SAYS,
    "block_message": BLOCK,
    "reason": "I ran git checkout in the live checkout twice today.",
}


def _step(card: dict[str, Any], op: str = "apply") -> dict[str, str]:
    return {
        "X-Test-Auth": "owner",
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": op,
        "X-Card-Step": "0",
    }


def test_nothing_is_created_until_the_press_and_then_exactly_the_ticks(tmp_path, monkeypatch):
    state = _State(tmp_path)

    async def go(c):
        r = await c.post("/api/cards/agent/request-hook", json=ASK, headers=AGENT)
        assert r.status == 200, await r.text()
        card = await r.json()
        assert state._hook_store.list_all() == []
        first = card["plan"]["apply"][0]
        assert (first["body"]["scope_bot"], first["body"]["scope_folder"]) == ("m-1", "")
        # The agent cannot name a scope.
        r = await c.post(
            "/api/cards/agent/request-hook", json={**ASK, "scope_bot": ""}, headers=AGENT
        )
        assert r.status == 400
        assert state._hook_store.list_all() == []
        # The person ticks the folder instead of the bot: the card re-previews.
        r = await c.post(
            f"/api/cards/{card['id']}/preview",
            json={
                "params": {**card["params"], "scope_bot": "", "scope_folder": REPO},
                "revision": card["revision"],
            },
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status == 200, await r.text()
        ticked = await r.json()
        step = ticked["plan"]["apply"][0]
        assert (step["body"]["scope_bot"], step["body"]["scope_folder"]) == ("", REPO)
        # A replay of the plan shown before the tick is refused.
        r = await c.post(first["path"], json=first["body"], headers=_step(ticked))
        assert r.status in (400, 403, 409), await r.text()
        assert state._hook_store.list_all() == []
        r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
        live = await r.json()
        assert live["plan"]["apply"][0]["body"] == step["body"]
        # The press creates exactly what the boxes showed, as a hook like any other.
        r = await c.post(step["path"], json=step["body"], headers=_step(live))
        assert r.status == 200, await r.text()
        (hook,) = state._hook_store.list_all()
        assert (hook.scope_bot, hook.scope_folder, hook.command) == ("", REPO, SAYS)
        (stored,) = json.loads((tmp_path / "hooks.json").read_text())["hooks"]
        # The line is the card's, not the hook's: nothing new is stored.
        assert stored["id"] == hook.id and "block_message" not in stored
        r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
        applied = await r.json()
        assert applied["status"] == "applied", applied
        assert REPO in applied["title"]
        (undo,) = applied["plan"]["undo"]
        assert (undo["method"], undo["path"]) == ("DELETE", f"/api/hooks/{hook.id}")

    _run(state, go, monkeypatch)


def test_a_card_for_a_bot_deleted_while_it_waited_creates_nothing(tmp_path, monkeypatch):
    state = _State(tmp_path)
    monkeypatch.setattr(hooks_scripts, "_bot_configured", lambda member_id: False)

    async def go(c):
        r = await c.post("/api/cards/agent/request-hook", json=ASK, headers=AGENT)
        card = await r.json()
        step = card["plan"]["apply"][0]
        assert step["body"]["scope_bot"] == "m-1"
        r = await c.post(step["path"], json=step["body"], headers=_step(card))
        assert r.status == 409, await r.text()
        assert (await r.json())["code"] == "bot_deleted"
        assert state._hook_store.list_all() == []

    _run(state, go, monkeypatch)


def test_a_folder_swapped_for_a_link_during_the_bot_check_creates_nothing(tmp_path, monkeypatch):
    """The store checks the folder where it resolves it, after the handler's last
    wait, so a link swapped in while the bot check runs cannot save the other tree."""
    project, other = tmp_path / "work" / "project", tmp_path / "work" / "other"
    project.mkdir(parents=True)
    other.mkdir()
    folder = os.path.realpath(project)
    state = _State(tmp_path)

    def swap_then_configured(member_id: str) -> bool:
        project.rmdir()
        make_dir_link(project, other)
        return True

    monkeypatch.setattr(hooks_scripts, "_bot_configured", swap_then_configured)

    async def go(c):
        r = await c.post("/api/cards/agent/request-hook", json=ASK, headers=AGENT)
        card = await r.json()
        r = await c.post(
            f"/api/cards/{card['id']}/preview",
            json={
                "params": {**card["params"], "scope_bot": "m-1", "scope_folder": folder},
                "revision": card["revision"],
            },
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status == 200, await r.text()
        r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
        live = await r.json()
        step = live["plan"]["apply"][0]
        assert (step["body"]["scope_bot"], step["body"]["scope_folder"]) == ("m-1", folder)
        r = await c.post(step["path"], json=step["body"], headers=_step(live))
        assert r.status == 409, await r.text()
        assert (await r.json())["code"] == "folder_moved"
        assert state._hook_store.list_all() == []

    _run(state, go, monkeypatch, folder=folder)


def test_the_tool_sends_only_the_hook_fields_under_the_strict_key(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import server_request as tools

    sent: list[tuple[str, dict[str, Any], str | None]] = []
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: (SK, ""))

    def post(path, body=None, *, session_key=None, **_kw):
        sent.append((path, dict(body or {}), session_key))
        return {"id": "cc_1", "status": "pending", "title": "Add", "risk": "x", "params": {}}

    monkeypatch.setattr(mcp_core, "_post", post)
    out = json.loads(tools.propose_hook("propose_hook", {**ASK, "scope_bot": "", "x": 1}))
    assert sent == [(tools.REQUEST_HOOK_PATH, ASK, SK)]
    assert out["card"] == {"id": "cc_1", "status": "pending", "title": "Add", "risk": "x"}
    assert "end your turn" in out["next"]


def test_the_tool_refuses_without_a_strict_identity(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import server_request as tools

    monkeypatch.setattr(
        mcp_core, "require_strict_session_key", lambda refusal: ("", refusal + " (why)")
    )
    monkeypatch.setattr(mcp_core, "_post", lambda *a, **k: pytest.fail("posted"))
    out = tools.propose_hook("propose_hook", ASK)
    assert out.startswith("Error: propose_hook needs an identified session")


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ({"error": "not here", "code": "unattended"}, "Error: not here (unattended)"),
        ({"error": "not here"}, "Error: not here"),
        (["not", "a", "dict"], "Error: unexpected gateway answer"),
    ],
)
def test_a_refused_or_odd_gateway_answer_is_said_plainly(monkeypatch, answer, said):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import server_request as tools

    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: (SK, ""))
    monkeypatch.setattr(mcp_core, "_post", lambda *a, **k: answer)
    out = tools.propose_hook("propose_hook", ASK)
    assert out.startswith(said)
    if isinstance(answer, dict):
        assert out.endswith("No card was shown.")


def test_a_confirmed_folder_is_saved_as_checked_and_a_moved_one_raises(tmp_path):
    store = ScriptHookStore(tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    folder = os.path.realpath(real)
    body = {"name": "n", "event": "PreToolUse", "command": GUARD, "scope_folder": folder}
    assert store.create(body, confirmed_folder=True).scope_folder == folder
    spelled = os.path.join(folder, "..", "real")  # resolves to *folder*, is not it
    with pytest.raises(hook_scope.FolderMoved):
        store.create({**body, "scope_folder": spelled}, confirmed_folder=True)
    assert len(store.list_all()) == 1
    # Without the flag the store still resolves what it is given.
    assert store.create({**body, "scope_folder": spelled}).scope_folder == folder


@pytest.mark.parametrize(
    ("name", "does"),
    [
        ("禁止直接修改生产配置", "停止对 /work/repo 的 git checkout"),
        ("本番設定を直接変更しない", "/work/repo での git checkout を止める"),
        ("체크아웃 보호", "/work/repo 에서 git checkout 을 막습니다."),
        ("लाइव चेकआउट सुरक्षा", "/work/repo में git checkout रोकता है।"),
        ("Live-Checkout schützen", "Stoppt git checkout in /work/repo."),
    ],
)
def test_a_name_and_does_line_in_any_language_are_accepted(name, does):
    """Neither check counts words or reads a word list, so a short name in a spaced
    language (Korean, German) passes as a long one in an unspaced one does."""
    out = catalog.validate_params(KIND, _params(name=name, does=does))
    assert (out["name"], out["does"]) == (name, does)


def test_a_cancelled_card_creates_nothing(tmp_path, monkeypatch):
    state = _State(tmp_path)

    async def go(c):
        r = await c.post("/api/cards/agent/request-hook", json=ASK, headers=AGENT)
        card = await r.json()
        step = card["plan"]["apply"][0]
        r = await c.post(
            f"/api/cards/{card['id']}/cancel",
            json={"revision": card["revision"]},
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status in (200, 204), await r.text()
        r = await c.post(step["path"], json=step["body"], headers=_step(card))
        assert r.status >= 400, await r.text()
        assert state._hook_store.list_all() == []

    _run(state, go, monkeypatch)


def test_a_bot_rename_is_no_conflict_for_the_press():
    from kiro_crew.dashboard.change_cards_readers import comparable_state

    assert comparable_state(KIND, {"bot_name": "Ray Bot"}) == comparable_state(
        KIND, {"bot_name": "Renamed Bot"}
    )


@pytest.mark.parametrize(
    "reason",
    [
        "",
        "   ",
        "twice today",
        "I ran git fetch twice today",
        "I ran git fetch. I ran it again.",
        "I ran git fetch\ntwice.",
        "I ran git fetch\u200b twice.",
    ],
)
def test_a_why_that_is_not_one_full_sentence_is_refused(reason):
    from kiro_crew.change_card_hook import reason_line

    with pytest.raises(catalog.CardCatalogError) as exc:
        reason_line(reason)
    assert exc.value.code == "invalid_param"


@pytest.mark.parametrize(
    "reason",
    [
        "I ran git fetch in the live checkout twice today.",
        "We pushed to main by mistake!",
        "Ich habe zweimal git fetch im Live-Checkout ausgeführt.",
        "我今天在线上检出里跑了两次 git fetch。",
        "저는 오늘 같은 체크아웃에서 git fetch를 두 번 실행했습니다.",
        "मैंने आज git fetch दो बार चलाया।",
        "Ho eseguito git fetch due volte oggi.",
        "Ejecuté git fetch dos veces hoy.",
        "Executei git fetch duas vezes hoje.",
        # Accepted limit: a sentence with no subject is not detected in any language.
        "Ran git fetch twice.",
    ],
)
def test_a_full_sentence_in_any_language_is_the_cards_why(reason):
    from kiro_crew.change_card_hook import reason_line

    assert reason_line(f"  {reason} ") == reason


def test_a_fragment_why_goes_back_to_the_agent_and_raises_no_card(tmp_path, monkeypatch):
    state = _State(tmp_path)

    async def go(c):
        r = await c.post(
            "/api/cards/agent/request-hook",
            json={**ASK, "reason": "twice today"},
            headers=AGENT,
        )
        assert r.status == 400, await r.text()
        assert "full stop" in (await r.json())["error"]

    _run(state, go, monkeypatch)


def test_the_request_route_declares_its_action():
    from kiro_crew.dashboard.route_access import ROUTES

    assert ("POST", "/api/cards/agent/request-hook") in ROUTES


def test_a_channel_linked_chat_offers_its_own_slots_folder(tmp_path, monkeypatch):
    """A linked chat's turns run on the channel's key; the card still offers its project."""
    from types import SimpleNamespace

    from kiro_crew import hook_scope
    from kiro_crew.dashboard.handlers._shared_workspace import install_hook_scope_projects

    monkeypatch.setattr(hook_scope, "_member_id_for", lambda sk: "")
    linked = SimpleNamespace(
        key="chat-7", linked_session_key="slack:C1:1700.1", project=str(tmp_path)
    )
    install_hook_scope_projects(SimpleNamespace(_slots={"chat-7": linked}))
    assert request_hook._offered_scope("slack:C1:1700.1") == ("", os.path.realpath(tmp_path))


def test_the_proposed_command_is_described_in_the_shell_this_computer_runs():
    """A hook runs through cmd.exe on Windows, so a POSIX guard proposed there would deny
    every call it matches; the agent is told which shell it is writing for."""
    from kiro_crew.mcp_tools.catalog import server_request

    tool, field = server_request._hook_shell("win32")
    assert "cmd.exe" in tool and "cmd.exe" in field
    assert "POSIX" not in tool + field
    tool, field = server_request._hook_shell("linux")
    assert "POSIX" in tool and "POSIX" in field


def test_the_card_names_a_bot_by_the_same_lookup_the_press_checks(monkeypatch):
    """One bot with the id is named; two bots sharing it, or none, name no bot, as
    the press then refuses the id too."""
    from types import SimpleNamespace

    from kiro_crew.config import KiroCrewConfig

    def config(**agents):
        return SimpleNamespace(agents=agents)

    one = config(helper=SimpleNamespace(member_id="m-1", display_name="Release Helper"))
    two = config(
        a=SimpleNamespace(member_id="m-1", display_name="A"),
        b=SimpleNamespace(member_id="m-1", display_name="B"),
    )
    for cfg, named in ((one, True), (two, False), (config(), False)):
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, cfg=cfg: cfg))
        label = request_hook._bot_label("m-1")
        assert (label is not None) is named, (cfg, label)
        assert hooks_scripts._bot_configured("m-1") is named


# ── block_message: the line the agent reads when the hook stops a call ──


def test_the_card_shows_the_line_the_agent_reads_after_what_it_does():
    preview = _preview(_params(command=SAYS, block_message=BLOCK))
    fields = [c.get("field") for c in preview["changes"]]
    assert "hook_effect" in fields
    message_index = fields.index("hook_effect") + 1
    assert fields[message_index] == "hook_block_message"
    assert preview["changes"][message_index]["after"] == BLOCK
    assert "block_message" not in preview["apply"][0]["body"]


def test_a_card_raised_before_the_line_existed_still_previews_without_its_row():
    preview = _preview(_params())
    assert "hook_block_message" not in [c.get("field") for c in preview["changes"]]


@pytest.mark.parametrize(
    "line",
    [
        "No git fetch here: use git show.",  # not in the command
        "No git checkout here:\nread files with git show instead.",
        "No git checkout\there.",
        "No git checkout here\u200b.",
        "",
    ],
)
def test_a_line_that_is_not_one_line_of_the_command_is_refused(line):
    command = f'echo "{line}" >&2; exit 2' if "fetch" not in line else SAYS
    with pytest.raises(catalog.CardCatalogError):
        catalog.validate_params(KIND, _params(command=command, block_message=line))


def _ask(state: _State, monkeypatch, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    async def go(c):
        r = await c.post("/api/cards/agent/request-hook", json=body, headers=AGENT)
        return r.status, await r.json()

    return _run(state, go, monkeypatch)


def test_a_hook_request_without_the_line_raises_no_card(tmp_path, monkeypatch):
    state = _State(tmp_path)
    for body in (
        {k: v for k, v in ASK.items() if k != "block_message"},
        {**ASK, "block_message": " "},
    ):
        status, answer = _ask(state, monkeypatch, body)
        assert status == 400, answer
        assert "'block_message' is required" in answer["error"]
        assert "what to do instead" in answer["error"]
    assert state._change_card_store.pending(SLOT) == []


def test_a_line_the_command_does_not_hold_raises_no_card(tmp_path, monkeypatch):
    state = _State(tmp_path)
    status, answer = _ask(state, monkeypatch, {**ASK, "block_message": "No git fetch here."})
    assert status == 400, answer
    assert "word for word" in answer["error"] and "double quotes" in answer["error"]
    assert state._change_card_store.pending(SLOT) == []


def test_the_tool_asks_for_the_line_and_says_what_it_is():
    from kiro_crew.mcp_tools.catalog import server_request as catalog_tools

    (tool,) = [t for t in catalog_tools.schemas() if t["name"] == "propose_hook"]
    assert "block_message" in tool["inputSchema"]["required"]
    assert "what to do instead" in tool["inputSchema"]["properties"]["block_message"]["description"]
    assert "first line the command printed to stderr" in tool["description"]
