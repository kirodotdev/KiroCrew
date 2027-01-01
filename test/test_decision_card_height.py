"""A page too tall to see at one look is refused, before anything is saved.

A drawing and the whole card round it are measured in its picture (a fake one here: this suite
needs no browser), a plain page by its lines. What cannot be measured opens, and a stored card is never measured again.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` and ``bot_session`` are fixtures
    OPEN,
    _bot,
    _pictures_under,
    bot_session,
    env,
)

from kiro_crew import mcp_mate_decision_cards
from kiro_crew.dashboard import decision_card_checks, decision_card_picture, decision_cards
from kiro_crew.dashboard.handlers import agent_panel
from kiro_crew.dashboard_page_image import PNG_SIGNATURE, PageImage

URL = "/api/agent-decision/open"
PLAIN = {k: v for k, v in OPEN.items() if k not in ("big", "chart", "body_html")}
DRAWN = '<svg viewBox="0 0 350 90" width="100%"><text x="18" y="60">9 GB</text></svg>'
CARD = {**PLAIN, "body_html": DRAWN, "preview": True}
OLD_TOOL = {k: v for k, v in CARD.items() if k != "preview"}
LIMIT = decision_card_checks.EVIDENCE_MAX
MOST = LIMIT + decision_card_checks.DRAWN_SLACK


def _pre(lines: int) -> str:
    """Code counts nothing as words, so only its height speaks against it."""
    return "<pre>" + "\n".join(f"line {n}" for n in range(lines)) + "</pre>"


@pytest.fixture
def measured(env, bot_session, monkeypatch, tmp_path):  # noqa: F811
    """The app, its state, and the sizes the next picture measures."""
    state, _, _, _, _, app = env
    app.middlewares.append(bot_session)
    sizes = {"phone": 90, "computer": 108, "words": 3}

    def take(_bot, _fields):
        return PageImage(PNG_SIGNATURE + b"x", 734, 900), dict(sizes)

    monkeypatch.setattr(decision_card_picture, "take", take)
    _pictures_under(monkeypatch, tmp_path)
    return state, app, sizes


async def _open(client, card):
    reply = await client.post(URL, json=card, headers=_bot())
    return reply.status, await reply.json()


async def _mine(client):
    reply = await client.post("/api/agent-decision/list", headers=_bot())
    return [(c["title"], c["status"]) for c in (await reply.json())["cards"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("phone, computer", [(299, 299), (LIMIT, 200), (MOST, 1), (1, MOST)])
async def test_a_drawing_that_fits_or_is_a_few_pixels_over_goes_on(measured, phone, computer):
    state, app, sizes = measured
    sizes.update(phone=phone, computer=computer)
    async with TestClient(TestServer(app)) as client:
        status, reply = await _open(client, CARD)
        assert status == 200 and reply["draft"]["drawing"] == sizes
        assert (await _open(client, {**CARD, "draft": reply["card_id"]}))[0] == 200
    assert [c["title"] for c in decision_cards.open_cards(state)] == [CARD["title"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [CARD, OLD_TOOL], ids=["looks first", "older tool"])
@pytest.mark.parametrize("phone, computer", [(MOST + 1, 200), (200, MOST + 1), (500, 480)])
async def test_a_taller_one_leaves_no_card_and_no_draft(measured, card, phone, computer):
    state, app, sizes = measured
    sizes.update(phone=phone, computer=computer)
    async with TestClient(TestServer(app)) as client:
        status, reply = await _open(client, card)
        assert (status, reply["code"]) == (400, "invalid_card")
        for part in (
            f"{phone}px high in the narrowest card",
            f"{computer}px in the widest",
            f"the limit is {LIMIT}px in both",
            f"Take out at least {max(phone, computer) - LIMIT}px",
        ):
            assert part in reply["error"]
        assert await _mine(client) == [] == decision_cards.open_cards(state)
        # Mended, the same question opens as any other does.
        sizes.update(phone=250, computer=299)
        assert (await _open(client, card))[0] == 200
        assert len(await _mine(client)) == 1


@pytest.mark.asyncio
async def test_a_second_call_that_grew_is_refused_and_the_draft_stays(measured):
    state, app, sizes = measured
    async with TestClient(TestServer(app)) as client:
        _, first = await _open(client, CARD)
        sizes.update(phone=500)
        for again in ({**CARD, "draft": first["card_id"]}, CARD):
            assert (await _open(client, again))[0] == 400
        assert await _mine(client) == [(CARD["title"], "draft")]
    assert decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_a_tall_drawing_is_refused_though_its_picture_cannot_be_written(
    measured, monkeypatch
):
    state, app, sizes = measured
    sizes.update(phone=500)

    def full(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(agent_panel, "spool_png", full)
    async with TestClient(TestServer(app)) as client:
        assert (await _open(client, CARD))[0] == 400
        assert await _mine(client) == []


@pytest.mark.asyncio
async def test_a_tall_card_that_is_already_open_stays_as_it_is(measured, monkeypatch):
    state, app, sizes = measured
    sizes.update(phone=500)
    with monkeypatch.context() as m:
        m.setattr(decision_card_checks, "EVIDENCE_MAX", 2000)
        async with TestClient(TestServer(app)) as client:
            assert (await _open(client, OLD_TOOL))[0] == 200
            (card,) = decision_cards.open_cards(state)
            m.setattr(decision_card_checks, "EVIDENCE_MAX", LIMIT)
            assert (await _open(client, {**OLD_TOOL, "title": "Another?"}))[0] == 400
            assert await _mine(client) == [(CARD["title"], "open")]
    assert decision_cards.open_cards(state) == [card]


def test_the_bot_is_told_to_mend_it_and_call_again():
    error = decision_card_checks.too_tall({"phone": 500, "computer": 480})
    reply = {"error": error, "code": "invalid_card"}
    text = mcp_mate_decision_cards.call("decision_card", CARD, "sk", lambda *_a, **_k: reply, None)
    for part in ("500px", "480px", "300px", "at least 200px", "Fix this and call decision_card"):
        assert part in text


WHOLE = 680  # px, as the RFC has it


@pytest.mark.asyncio
@pytest.mark.parametrize("over, status", [(decision_card_checks.DRAWN_SLACK, 200), (30, 400)])
@pytest.mark.parametrize("width", ["phone", "computer"])
async def test_a_low_drawing_in_a_card_that_is_too_tall_is_refused(measured, width, over, status):
    state, app, sizes = measured
    sizes.update(phone_card=500, computer_card=500, phone_words=130, computer_words=130)
    sizes.update({width: 240, f"{width}_card": WHOLE + over})
    async with TestClient(TestServer(app)) as client:
        got, reply = await _open(client, CARD)
        assert got == status and len(await _mine(client)) == (status == 200)
    if status == 400:
        for part in (
            "the whole card is too tall",
            f"the limit is {WHOLE}px in both",
            "at least 30px",
            "title and subtitle take 130px, the drawing 240px and the answers with the rest 340px",
        ):
            assert part in reply["error"]
        assert "the drawing in body_html is too tall" not in reply["error"]


def test_both_faults_are_told_at_once():
    told = decision_card_checks.too_tall({"phone": 400, "computer": 1, "phone_card": 800})
    assert "the drawing in body_html is too tall" in told and "the whole card is too tall" in told


def test_the_limit_is_the_trays_own_most():
    source = Path(__file__).parents[1] / "website/src/decisionCards/tray/constants.ts"
    assert f"export const OPEN_MAX_H = {WHOLE}\n" in source.read_text(encoding="utf-8")


def test_no_measure_is_no_fault():
    assert decision_card_checks.too_tall({}) == ""


# ── a page of words ──


def _faults(**over) -> str:
    try:
        decision_cards.validate_open({**PLAIN, **over})
    except decision_cards.CardError as exc:
        return exc.message
    return ""


def test_a_plain_page_is_refused_by_its_lines():
    # 26px around the code and 18px a line: 17 lines are 332px, 18 are 350px.
    assert _faults(body_html=_pre(17)) == ""
    told = _faults(body_html=_pre(18))
    for part in (
        "about 350px high on a narrow phone",
        "an estimate from its lines",
        "at least 50px",
    ):
        assert part in told


@pytest.mark.parametrize(
    "drawn, page",
    [
        # What each stood at in the dashboard, 390px wide, less the 22px band around it.
        (316, "<pre>" + "\n".join(f"line {n} of the log" for n in range(16)) + "</pre>"),
        (86, f"<p>{'字' * 84}</p>"),
        # A line after a <br> has no margin of its own.
        (256, f"<h4>12 hosts</h4><p>{'<br>'.join(['host is full'] * 11)}</p>"),
        (187, f"<h4>9 GB<br>of 12 GB</h4><p>{'<br>'.join(['host is full'] * 6)}</p>"),
    ],
)
def test_the_height_worked_out_is_close_to_the_one_drawn(drawn, page):
    blocks = decision_card_checks._parsed(page).blocks
    worked_out = decision_card_checks._plain_height(blocks)
    assert abs(worked_out - drawn) <= 32 < decision_card_checks.PLAIN_SLACK


def test_a_chart_and_what_the_answers_say_are_not_measured():
    rows = [{"name": "License scan", "state": "bad", "note": "字" * 30}] * 4
    says = [{**a, "effect": "Stops the nightly job until it is started."} for a in OPEN["answers"]]
    assert _faults(chart={"type": "checks", "rows": rows}, answers=says) == ""


def test_the_tool_names_the_gateways_limit():
    assert mcp_mate_decision_cards.EVIDENCE_MAX == LIMIT
    assert mcp_mate_decision_cards.CARD_MAX == decision_card_checks.CARD_MAX == WHOLE
