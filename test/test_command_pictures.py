"""The picture a Bot draws for its own command: what it may hold, and which card it reaches."""

from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import _bot, bot_session, env  # noqa: F401

from kiro_crew.dashboard import command_pictures as pictures
from kiro_crew.dashboard.decision_card_page import PageFault
from kiro_crew.dashboard.handlers import command_pictures as routes
from kiro_crew.dashboard.slot_projection import _tray_marks

CMD = "npm run deploy -- --stage test"
SVG = (
    '<svg viewBox="0 0 384 112"><rect x="1" y="8" width="182" height="94" rx="12" fill="#4a2a22"/>'
    '<text x="18" y="36">测试站</text><text x="84" y="70" font-size="27">2.4.0</text></svg>'
)
URL = "/api/agent-decision/command-picture"


def _same(text: str) -> str:
    return text


def _slot(turn: int = 3) -> SimpleNamespace:
    return SimpleNamespace(_turn_generation=turn, turn_running=True, _command_pictures={})


def test_a_picture_is_kept_as_an_image_in_the_cards_own_type() -> None:
    url = pictures.check(SVG, CMD, _same)
    svg = base64.b64decode(url.removeprefix("data:image/svg+xml;base64,")).decode()
    assert "测试站" in svg and 'font-family="system-ui' in svg and 'font-size="14"' in svg
    own = SVG.replace("<svg ", '<svg font-size="15" ')
    kept = base64.b64decode(pictures.check(own, CMD, _same).partition(",")[2]).decode()
    assert 'font-size="15"' in kept and 'font-size="14"' not in kept


@pytest.mark.parametrize(
    ("svg", "told"),
    [
        (SVG.replace("</svg>", "<script>1</script></svg>"), "<script>"),
        (SVG.replace("</svg>", '<a href="https://x.example"/></svg>'), "<a>"),
        (SVG.replace("0 0 384 112", "0 0 384 400"), "viewBox"),
        (SVG.replace("0 0 384 112", "0 0 1000 112"), "viewBox"),
        (SVG.replace("0 0 384 112", "0 0 384 \uff11\uff11\uff12"), "viewBox"),
        (SVG.replace('font-size="27"', 'font-size="4"'), "font-size"),
        (SVG.replace('font-size="27"', 'font-family="monospace"'), "font-family"),
        (SVG.replace("测试站", "🔒 命令原文"), "says"),
        (SVG.replace("测试站", "Checked by Kiro Crew"), "says"),
        (SVG.replace("测试站", "允许一次"), "says"),
        (SVG.replace("测试站", "Allow <tspan>once</tspan>"), "says"),
        (SVG.replace("测试站", "$ ls"), "command"),
        (SVG.replace("测试站", CMD), "command"),
        ("", "<svg>"),
        (None, "<svg>"),
        (SVG + " " * pictures.PICTURE_MAX_BYTES, "bytes"),
    ],
)
def test_a_picture_that_could_pass_for_the_card_is_refused(svg: object, told: str) -> None:
    with pytest.raises(PageFault, match=told):
        pictures.check(svg, CMD, _same)


@pytest.mark.parametrize(
    "own",
    ['width="384" height="4000"', "height='4000' preserveAspectRatio='none'", 'width="100%"', ""],
)
def test_a_picture_has_the_shape_that_was_checked_whatever_size_it_gives_itself(own: str) -> None:
    from defusedxml import ElementTree

    told = SVG.replace("<svg ", f"<svg {own} ")
    kept = base64.b64decode(pictures.check(told, CMD, _same).partition(",")[2]).decode()
    root = ElementTree.fromstring(kept)
    assert (root.get("width"), root.get("height")) == ("384", "112")
    assert root.get("viewBox") == "0 0 384 112" and root.get("preserveAspectRatio") is None


def test_a_word_of_an_answer_inside_a_longer_line_is_fine() -> None:
    assert pictures.check(SVG.replace("测试站", "Trust store 2.4"), CMD, _same)


def test_a_picture_reaches_only_its_own_command_in_its_own_turn() -> None:
    slot = _slot()
    ref = pictures.hand(slot, CMD, "data:one", 3)
    assert pictures.match(slot, CMD) == ref and pictures.read(slot, ref) == "data:one"
    for changed in (CMD + " ", CMD + "x", CMD.replace("test", "prod"), ""):
        assert pictures.match(slot, changed) == ""
    slot._turn_generation += 1
    assert pictures.match(slot, CMD) == ""


def test_the_last_picture_for_a_command_wins_and_old_ones_go() -> None:
    slot = _slot()
    first = pictures.hand(slot, CMD, "data:one", 3)
    second = pictures.hand(slot, CMD, "data:two", 3)
    assert pictures.match(slot, CMD) == second and pictures.read(slot, first) == ""
    for i in range(pictures.KEPT):
        pictures.hand(slot, f"echo {i}", "data:x", 3)
    assert pictures.match(slot, CMD) == "" and len(slot._command_pictures) == pictures.KEPT


def _running(slot) -> None:
    """A turn runs in *slot*, until its task is taken off."""
    slot.task = asyncio.get_running_loop().create_future()


def _mount(app):
    app.router.add_post(URL, routes.api_agent_command_picture)
    app.router.add_get("/api/command-cards/{slot}/face", routes.api_command_card_face)


@pytest.mark.asyncio
async def test_a_bot_gives_a_picture_and_the_owner_reads_it(env, bot_session):  # noqa: F811
    _state, slot, _other, _, _, app = env
    app.middlewares.append(bot_session)
    _mount(app)
    async with TestClient(TestServer(app)) as client:
        _running(slot)
        plain = await client.post(URL, json={"command": CMD, "picture": SVG})
        assert plain.status == 403 and (await plain.json())["code"] == "session_unattested"
        bad = await client.post(URL, json={"command": CMD, "picture": "<svg/>"}, headers=_bot())
        assert bad.status == 400 and (await bad.json())["code"] == "invalid_picture"
        good = await client.post(URL, json={"command": CMD, "picture": SVG}, headers=_bot())
        assert good.status == 200, await good.text()
        ref = pictures.match(slot, CMD)
        assert ref
        face = await client.get(f"/api/command-cards/{slot.key}/face", params={"picture": ref})
        assert (await face.json())["picture"].startswith("data:image/svg+xml;base64,")
        none = await client.get(f"/api/command-cards/{slot.key}/face", params={"picture": "no"})
        assert none.status == 200 and "picture" not in await none.json()
        assert (await client.get("/api/command-cards/nope/face")).status == 404
        # Someone else learns nothing, not even whether the chat is there.
        for key in (slot.key, "nope"):
            other = await client.get(
                f"/api/command-cards/{key}/face",
                params={"picture": ref},
                headers={"X-Test-User": "someone-else"},
            )
            assert other.status == 403 and (await other.json())["code"] == "owner_only"


@pytest.mark.asyncio
@pytest.mark.parametrize("while_it", ["finds its caller", "checks the picture"])
async def test_a_picture_of_a_turn_that_ended_meanwhile_leaves_the_later_ones_alone(
    env, bot_session, monkeypatch, while_it  # noqa: F811
):
    _state, slot, _other, _, _, app = env
    app.middlewares.append(bot_session)
    _mount(app)
    check, caller, now = pictures.check, routes._caller_thread, []

    def next_turn():
        # It gives its own picture for the same command.
        slot._turn_generation += 1
        now.append(pictures.hand(slot, CMD, "data:now", slot._turn_generation))

    def slow_check(*args):
        next_turn()
        return check(*args)

    async def slow_caller(*args):
        found = await caller(*args)
        next_turn()
        return found

    if while_it == "checks the picture":
        monkeypatch.setattr(pictures, "check", slow_check)
    else:
        monkeypatch.setattr(routes, "_caller_thread", slow_caller)
    _running(slot)
    async with TestClient(TestServer(app)) as client:
        given = await client.post(URL, json={"command": CMD, "picture": SVG}, headers=_bot())
        assert given.status == 409 and (await given.json())["code"] == "turn_over"
    assert pictures.match(slot, CMD) == now[0] and pictures.read(slot, now[0]) == "data:now"


@pytest.mark.asyncio
async def test_a_picture_of_a_turn_stopped_meanwhile_is_refused_with_no_later_turn(
    env, bot_session, monkeypatch  # noqa: F811
):
    _state, slot, _other, _, _, app = env
    app.middlewares.append(bot_session)
    _mount(app)
    _running(slot)
    check = pictures.check

    def stopped_check(*args):
        slot.task = None
        return check(*args)

    monkeypatch.setattr(pictures, "check", stopped_check)
    async with TestClient(TestServer(app)) as client:
        given = await client.post(URL, json={"command": CMD, "picture": SVG}, headers=_bot())
        assert given.status == 409 and (await given.json())["code"] == "turn_over"
    assert pictures.match(slot, CMD) == ""


@pytest.mark.asyncio
async def test_with_the_preview_off_both_routes_refuse_and_no_picture_is_kept(
    env, bot_session, monkeypatch  # noqa: F811
):
    _state, slot, _other, _, _, app = env
    app.middlewares.append(bot_session)
    _mount(app)
    monkeypatch.setattr("kiro_crew.dashboard.decision_cards_gate.enabled", lambda cfg=None: False)
    async with TestClient(TestServer(app)) as client:
        given = await client.post(URL, json={"command": CMD, "picture": SVG}, headers=_bot())
        face = await client.get(f"/api/command-cards/{slot.key}/face")
        for answer in (given, face):
            assert answer.status == 404
            assert (await answer.json())["code"] == "decision_cards_preview_off"
    assert not getattr(slot, "_command_pictures", None)


def test_the_tray_is_told_which_request_is_a_shell_call_and_nothing_with_the_preview_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on = True
    monkeypatch.setattr("kiro_crew.dashboard.decision_cards_gate.enabled", lambda cfg=None: on)
    remote_shell = {"is_shell": "1", "tool_name": "run_command", "mcp_server": "workspace"}
    remote_shell["input_whole"] = "1"
    assert _tray_marks("now", remote_shell, str) == {"asked_at": "now", **remote_shell}
    assert _tray_marks("now", {"is_shell": "", "tool_name": "restart"}, str) == {
        "asked_at": "now",
        "tool_name": "restart",
    }
    on = False
    assert _tray_marks("now", remote_shell, str) == {}
