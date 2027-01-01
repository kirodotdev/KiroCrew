"""A Bot sees its drawn card before the person does, and the card is never lost on the way.

The draft: held back while its Bot looks, opened by the Bot's second call, by its deadline or
by a restart, and opened at once when no picture can be taken. The picture: this one card,
escaped, with no way out, over a fake browser run (this suite needs no browser).
"""

from __future__ import annotations

import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` and ``bot_session`` are fixtures
    OPEN,
    _bot,
    _fields,
    _locked,
    _pictures_under,
    _store,
    bot_session,
    env,
)

from kiro_crew import dashboard_verify, mcp_mate_decision_cards
from kiro_crew.dashboard import decision_card_images, decision_card_picture, decision_cards
from kiro_crew.dashboard.handlers import agent_panel
from kiro_crew.dashboard_page_image import PNG_SIGNATURE, PageImage
from kiro_crew.testing.clock import ManualClock

DRAWN = '<svg viewBox="0 0 350 90" width="100%"><text x="18" y="60">9 GB</text></svg>'
CARD = {**{k: v for k, v in OPEN.items() if k != "big"}, "body_html": DRAWN, "preview": True}
SIZES = {"phone": 90, "computer": 108, "words": 3}
URL = "/api/agent-decision/open"


@pytest.fixture
def seen(env, bot_session, monkeypatch, tmp_path):  # noqa: F811
    """The app, its state and frames, with a picture taken of every card put to it."""
    state, _, _, _, frames, app = env
    app.middlewares.append(bot_session)
    clock = ManualClock()
    state._decision_card_store = _store(tmp_path, clock)
    asked: list[str] = []

    def take(bot, fields):
        asked.append(fields["title"])
        return PageImage(PNG_SIGNATURE + b"x", 734, 900), dict(SIZES)

    monkeypatch.setattr(decision_card_picture, "take", take)
    _pictures_under(monkeypatch, tmp_path)
    return state, app, clock, asked, frames


def _shown(state) -> list[str]:
    return [card["title"] for card in decision_cards.open_cards(state)]


@pytest.mark.asyncio
async def test_the_first_call_gives_the_picture_and_the_second_opens_the_card(seen):
    state, app, _, asked, frames = seen
    async with TestClient(TestServer(app)) as client:
        first = await (await client.post(URL, json=CARD, headers=_bot())).json()
        assert Path(first["draft"]["path"]).read_bytes().startswith(PNG_SIGNATURE)
        assert first["draft"]["drawing"] == SIZES
        # Nobody is asked yet, in the list or over the socket; its Bot can find it.
        assert _shown(state) == [] and all(f[1]["cards"] == [] for f in frames)
        mine = await (await client.post("/api/agent-decision/list", headers=_bot())).json()
        assert [(c["status"], c["opens_in_secs"]) for c in mine["cards"]] == [("draft", 300)]
        better = {**CARD, "title": "Which one?", "draft": first["card_id"]}
        second = await (await client.post(URL, json=better, headers=_bot())).json()
    assert second == {"card_id": first["card_id"]}
    assert _shown(state) == ["Which one?"] == [c["title"] for c in frames[-1][1]["cards"]]
    # The second is measured too: it may have grown.
    assert asked == [CARD["title"], "Which one?"]


@pytest.mark.asyncio
async def test_a_second_call_that_names_no_draft_opens_the_one_with_its_title(seen):
    state, app, _, asked, _ = seen
    async with TestClient(TestServer(app)) as client:
        await client.post(URL, json=CARD, headers=_bot())
        await client.post(URL, json={**CARD, "title": "Another question?"}, headers=_bot())
        assert _shown(state) == []
        await client.post(URL, json=CARD, headers=_bot())
    assert _shown(state) == [CARD["title"]]
    assert asked == [CARD["title"], "Another question?", CARD["title"]]


@pytest.mark.asyncio
async def test_a_draft_its_bot_never_sends_again_opens_by_itself(seen):
    state, app, clock, _, frames = seen
    async with TestClient(TestServer(app)) as client:
        first = await (await client.post(URL, json=CARD, headers=_bot())).json()
        store = decision_cards.store_for(state)
        # The gateway's own timer is set for that moment, not for the card's expiry.
        assert store.next_expiry() == clock.time() + decision_cards.DRAFT_SECS
        assert state._decision_card_expiry_timer is not None
        clock.advance(decision_cards.DRAFT_SECS)
        await decision_cards.publish(state)
        assert _shown(state) == [CARD["title"]] == [c["title"] for c in frames[-1][1]["cards"]]
        # A Bot that comes back late still puts its better card in the place of the open one.
        late = {**CARD, "title": "Which one?", "draft": first["card_id"]}
        assert (await client.post(URL, json=late, headers=_bot())).status == 200
        assert _shown(state) == ["Which one?"]


@pytest.mark.asyncio
async def test_a_restart_opens_the_draft(tmp_path):
    clock = ManualClock()
    store = _store(tmp_path, clock)
    await store.warm()
    await store.open_saved(
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="dashboard:member-ada",
        fields=_fields(),
        opens_in=300,
    )
    assert store.list_open() == []
    again = _store(tmp_path, clock)
    await again.warm()
    assert [c["title"] for c in again.list_open()] == ["Which page?"]


@pytest.mark.asyncio
async def test_a_draft_an_older_gateway_opened_does_not_wake_the_timer_once_answered(tmp_path):
    """A gateway with no drafts opens one and leaves its time to open on the card's record."""
    clock = ManualClock()
    store = _store(tmp_path, clock)
    await store.warm()
    rec, _ = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    store._cards[rec["card_id"]]["opens_at"] = clock.time() + decision_cards.DRAFT_SECS
    await _locked(store, store.reserve, rec["card_id"])
    await store.flush()
    clock.advance(decision_cards.DRAFT_SECS + 1)
    again = _store(tmp_path, clock)
    await again.warm()
    assert [r["card_id"] for r in again.sending()] == [rec["card_id"]]
    assert again.next_expiry() == rec["expires"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["no browser", "raises", "slow", "disk"])
async def test_without_a_picture_the_card_opens_at_once(seen, monkeypatch, fault):
    state, app, _, _, _ = seen

    def boom(*_a):
        raise OSError("no")

    if fault == "disk":
        monkeypatch.setattr(agent_panel, "spool_png", boom)
    elif fault == "slow":
        monkeypatch.setattr(dashboard_verify, "REPLY_SECONDS", 0.0)
    else:
        none = lambda *_a: (PageImage(reason="no browser"), {})  # noqa: E731
        monkeypatch.setattr(decision_card_picture, "take", boom if fault == "raises" else none)
    async with TestClient(TestServer(app)) as client:
        reply = await (await client.post(URL, json=CARD, headers=_bot())).json()
    assert set(reply) == {"card_id"}
    assert _shown(state) == [CARD["title"]]


@pytest.mark.asyncio
async def test_only_a_drawn_card_from_a_tool_that_asks_is_held(seen):
    state, app, _, asked, _ = seen
    async with TestClient(TestServer(app)) as client:
        old_tool = {k: v for k, v in CARD.items() if k != "preview"}
        await client.post(URL, json=old_tool, headers=_bot())
        await client.post(URL, json={**OPEN, "title": "Plain?", "preview": True}, headers=_bot())
    # Measured all the same, for its height.
    assert _shown(state) == [CARD["title"], "Plain?"] and asked == [CARD["title"]]


@pytest.mark.asyncio
async def test_a_refused_or_failed_second_call_leaves_the_draft(seen, monkeypatch):
    state, app, clock, _, _ = seen
    async with TestClient(TestServer(app)) as client:
        first = await (await client.post(URL, json=CARD, headers=_bot())).json()
        again = {**CARD, "draft": first["card_id"]}
        wrong = await client.post(URL, json={**again, "kind": "x"}, headers=_bot())
        assert wrong.status == 400
        other = await client.post(URL, json=again, headers=_bot("dashboard:member-bob"))
        assert (await other.json())["code"] == "decision_card_draft_gone"

        def full(*_a):
            raise OSError("disk full")

        with monkeypatch.context() as m:
            m.setattr(decision_cards, "_write_locked", full)
            assert (await client.post(URL, json=again, headers=_bot())).status == 503
        with monkeypatch.context() as m:
            m.setattr(decision_cards, "STORE_FILE_MAX", 10)
            assert (await client.post(URL, json=again, headers=_bot())).status == 409
        clock.advance(decision_cards.DRAFT_SECS)
        await decision_cards.publish(state)
    assert _shown(state) == [CARD["title"]]


@pytest.mark.asyncio
async def test_an_answered_card_is_not_opened_again_by_a_late_second_call(seen):
    state, app, clock, _, _ = seen
    async with TestClient(TestServer(app)) as client:
        first = await (await client.post(URL, json=CARD, headers=_bot())).json()
        store = decision_cards.store_for(state)
        clock.advance(decision_cards.DRAFT_SECS)
        await decision_cards.publish(state)
        again = {**CARD, "draft": first["card_id"]}
        await _locked(store, store.reserve, first["card_id"])
        assert (await client.post(URL, json=again, headers=_bot())).status == 409
        await _locked(store, store.finish, first["card_id"])
        await decision_cards.publish(state)
        assert (await client.post(URL, json=again, headers=_bot())).status == 409
    assert _shown(state) == []


def test_the_tool_says_where_the_picture_is_and_what_opens_the_card():
    sent = []

    def post(path, body, session_key):
        sent.append(body)
        draft = {"path": "/h/p.png", "width": 734, "height": 900, "opens_in": 300}
        drawing = {"phone": 250, "computer": 301, "words": 80, "phone_card": 612}
        return {"card_id": "a" * 32, "draft": {**draft, "drawing": drawing}}

    args = {**OPEN, "draft": "a" * 32}
    text = mcp_mate_decision_cards.call("decision_card", args, "sk", post, lambda *_: "")
    assert sent[0]["preview"] is True and sent[0]["card_id"] == "a" * 32
    for part in (
        "Not open yet",
        "/h/p.png",
        "301px in the widest card",
        "the whole card 612 of the 680px",
        "80 words of the 100",
        "in 5 minutes",
    ):
        assert part in text
    assert "a" * 32 in text
    assert "Opened decision card" not in text


# ── the picture's document ──


def _card(**over):
    body = {**CARD, "title": "<b>&?", "subtitle": '"><script>x</script>', **over}
    return decision_cards.validate_open(body)


def test_the_document_holds_the_card_escaped_and_runs_only_its_own_scripts():
    art = (
        '<svg xmlns="http://www.w3.org/2000/svg"><rect width="9" height="9" fill="#111111"/></svg>'
    )
    look = {"surface": "#ffffff", "ink": "#111111", "muted": "#444444", "accent": "#0000aa"}
    html = decision_card_picture.compose("<i>Bot", _card(look={**look, "art": art}))
    assert "&lt;b&gt;&amp;?" in html and "&lt;i&gt;Bot" in html
    nonces = set(re.findall(r'<script nonce="(\w+)">', html))
    assert len(nonces) == 1 and html.count("<script") == 1
    assert "default-src 'none'" in html and "unsafe-inline'; script" not in html
    assert f"script-src 'nonce-{nonces.pop()}'" in html
    assert html.count('sandbox="allow-scripts"') == 2 and "http://" not in html
    assert "--accent:#0000aa" in html


def _order(html: str) -> str:
    """The answers in the order the narrow card has them: over its last line, or else on it."""
    above, foot = html.split("</iframe>")[1].split("</main>")[0].split("<div class=foot>")
    return "".join(re.findall(r">Say (\d)<", above if "Say" in above else foot))


@pytest.mark.parametrize("best", [0, 1, None])
def test_the_answers_stand_in_the_order_they_were_sent_as_on_the_card(best):
    answers = [{"id": str(i), "label": f"Say {i}", "recommended": i == best} for i in range(4)]
    for count, shown in ((2, "01"), (3, "012"), (4, "0123")):
        html = decision_card_picture.compose("Bot", _card(answers=answers[:count]))
        assert _order(html) == shown
        # The border that marks the recommended one is the pair's alone.
        assert ".pair>.on{border-color:var(--accent)}" in html
        assert ('<div class="pair">' in html) == (count == 2)
        if count == 2 and best is not None:
            assert f"<span class=on>Say {best}</span>" in html
    # One that cannot be taken back is picked, not pressed: both stand in their order.
    final = [{**answers[0], "final": True}, {**answers[1], "effect": "Gone for good."}]
    html = decision_card_picture.compose("Bot", _card(answers=final))
    assert "class=rows" in html and _order(html) == "01"
    assert html.count("Gone for good.") == 2 and "Recommended" not in html
    # Pictures stand as they were sent.
    tiles = _card(answers=[{**a, "picture": "<svg viewBox='0 0 4 3'/>"} for a in answers[:2]])
    html = decision_card_picture.compose("Bot", tiles)
    assert _order(html) == "01"


def test_an_answers_picture_is_the_one_the_card_holds():
    drawn = {"id": "a", "label": "Say 1", "picture": "<svg viewBox='0 0 4 3'/>", "effect": "Wide."}
    card = _card(answers=[drawn, {**drawn, "id": "b", "label": "Say 2"}])
    html = decision_card_picture.compose("Bot", card)
    held = card["media"]["pictures"]["a"]
    assert held.startswith("data:image/svg+xml;base64,") and f'<img src="{held}">' in html
    # A file is put in the page, which can load nothing.
    card["media"]["pictures"]["a"] = decision_card_images.REF + "x.webp"
    shown = decision_card_images.inline(card, {"x.webp": b"abc"})
    html = decision_card_picture.compose("Bot", shown)
    assert '<img src="data:image/webp;base64,YWJj">' in html and "file:" not in html
    # An only answer's name is on its button, not under its picture.
    html = decision_card_picture.compose("Bot", _card(answers=[drawn]))
    tile = html.split("class=tiles")[1].split("<div class=foot>")[0]
    assert "Wide." in tile and "Say 1" not in tile


def test_the_drawing_has_the_base_style_the_tray_gives_it():
    source = Path(__file__).parents[1] / "website/src/decisionCards/cardPaint.ts"
    paint = source.read_text(encoding="utf-8")
    # The strings of ``pageCss`` after its first, which holds the card's colours: the same, no more.
    strings = re.findall(r"^    '(.*)'", paint.split("function pageCss")[1].split("\n}\n")[0], re.M)
    assert "".join(strings) == decision_card_picture._PAGE_CSS
    for font in decision_card_picture._FONTS.split(";--"):
        assert font in paint


def test_it_is_measured_at_the_trays_own_narrowest_and_widest():
    source = Path(__file__).parents[1] / "website/src/decisionCards/tray/constants.ts"
    sizes = dict(re.findall(r"const (\w+) = ([\d.]+)$", source.read_text(encoding="utf-8"), re.M))
    # A 360px screen is the narrowest that ``openFit.test.ts`` holds the tray to.
    assert decision_card_picture.PHONE_WIDTH == round(360 * float(sizes["PHONE_OPEN_SHARE"]))
    assert decision_card_picture.COMPUTER_WIDTH == int(sizes["OPEN_W"])


def test_a_picture_that_cannot_be_taken_says_why(monkeypatch):
    shot = dashboard_verify.Shot(367, "x")
    monkeypatch.setattr(dashboard_verify.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(dashboard_verify, "_short_of_memory", lambda: "")
    monkeypatch.setattr(dashboard_verify, "find_browser", lambda: None)
    assert "browser" in dashboard_verify.picture("", shot)[0].reason
    monkeypatch.setattr(dashboard_verify, "find_browser", lambda: "/bin/true")
    monkeypatch.setattr(dashboard_verify, "find_launcher_python", lambda: "/bin/true")

    def late(*_a, **_k):
        raise dashboard_verify._TimedOut

    monkeypatch.setattr(dashboard_verify, "_drive", late)
    assert "limit" in dashboard_verify.picture("", shot)[0].reason
    assert not dashboard_verify._SLOT.locked()


@pytest.fixture
def own(tmp_path, monkeypatch):
    """A whole install of Kiro's Chromium, a sandbox that is enforced and browsing allowed."""
    from kiro_crew import sandbox
    from kiro_crew.browser_harness import chromium, governance, supervisor
    from kiro_crew.config import paths

    home = tmp_path / "crew"
    monkeypatch.setattr(paths, "config_dir", lambda: home)
    monkeypatch.setattr(supervisor, "_SUPERVISORS", {})
    monkeypatch.setattr(chromium, "cft_platform", lambda *_a: "linux64")
    monkeypatch.setattr(chromium, "wanted_build", lambda _p: chromium.BUILD_FULL)
    monkeypatch.setattr(sandbox, "applied_sandbox_state", lambda _m: {"state": "enforced"})
    monkeypatch.setattr(governance, "browse_denied", lambda *_a, **_k: False)
    runner = dashboard_verify.github_runner
    monkeypatch.setattr(runner, "agent_writable_roots", lambda: ())
    # Folders above the test's own are the machine's: a container can show root as another user.
    check, top = runner.check_provider_path_component, tmp_path.resolve()
    monkeypatch.setattr(
        runner,
        "check_provider_path_component",
        lambda path, **how: check(path, **how) if path.is_relative_to(top) else None,
    )
    exe = chromium.executable_path(home / "browser-harness", "linux64")
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    (exe.parents[1] / chromium.INSTALLATION_MARKER).write_text("done", encoding="utf-8")
    return home, exe


@pytest.mark.skipif(sys.platform != "linux", reason="pictures are taken on Linux only")
def test_a_card_and_only_a_card_may_use_kiros_own_chromium(own, monkeypatch):
    _, exe = own
    monkeypatch.setattr(dashboard_verify, "_SYSTEM_BROWSERS", ())
    monkeypatch.setattr(dashboard_verify, "_short_of_memory", lambda: "")
    monkeypatch.setattr(dashboard_verify, "find_launcher_python", lambda: "/bin/true")
    ran: list[str] = []

    def drive(_python, browser, *_a, **_k):
        ran.append(browser)
        return SimpleNamespace(image=PageImage(PNG_SIGNATURE, 1, 1), measured={})

    monkeypatch.setattr(dashboard_verify, "_drive", drive)
    assert dashboard_verify.find_browser() is None
    assert dashboard_verify.picture("", dashboard_verify.Shot(367, "x"))[0].png
    assert ran == [str(exe.resolve())]
    monkeypatch.setattr(dashboard_verify, "find_browser", lambda: "/system")
    dashboard_verify.picture("", dashboard_verify.Shot(367, "x"))
    assert ran[1:] == ["/system"]


@pytest.mark.skipif(sys.platform != "linux", reason="pictures are taken on Linux only")
@pytest.mark.parametrize(
    "why", ["off", "unenforced", "policy", "replacing", "half", "linked", "open", "broken"]
)
def test_kiros_own_chromium_is_refused(own, monkeypatch, why):
    from kiro_crew import sandbox
    from kiro_crew.browser_harness import chromium, governance, supervisor

    home, exe = own
    assert dashboard_verify._kiro_chromium() == str(exe.resolve())
    if why in ("off", "unenforced"):
        monkeypatch.setattr(sandbox, "applied_sandbox_state", lambda _m: {"state": why})
    elif why == "policy":
        monkeypatch.setattr(governance, "browse_denied", lambda *_a, **_k: True)
    elif why == "replacing":
        supervisor.get_supervisor(home).replacing_chromium = True
    elif why == "half":
        (exe.parents[1] / chromium.INSTALLATION_MARKER).unlink()
    elif why == "linked":
        exe.parents[1].rename(home / "elsewhere")  # rename-ok: this test runs on Linux only
        exe.parents[1].symlink_to(home / "elsewhere")
    elif why == "open":
        exe.chmod(0o777)
    else:

        def broken(_mode):
            raise RuntimeError("no policy")

        monkeypatch.setattr(sandbox, "applied_sandbox_state", broken)
    assert dashboard_verify._kiro_chromium() is None


@pytest.mark.skipif(sys.platform != "linux", reason="pictures are taken on Linux only")
def test_three_cards_at_once_are_pictured_one_after_another(monkeypatch):
    monkeypatch.setattr(dashboard_verify, "_short_of_memory", lambda: "")
    monkeypatch.setattr(dashboard_verify, "find_browser", lambda: "/system")
    monkeypatch.setattr(dashboard_verify, "find_launcher_python", lambda: "/bin/true")
    running, most = [], []
    all_asked = threading.Barrier(3)

    def drive(*_a, **_k):
        running.append(1)
        most.append(len(running))
        running.pop()
        return SimpleNamespace(image=PageImage(PNG_SIGNATURE, 1, 1), measured={})

    def ask(_n):
        all_asked.wait(10)
        return dashboard_verify.picture("", dashboard_verify.Shot(367, "x"))[0].png

    monkeypatch.setattr(dashboard_verify, "_drive", drive)
    with ThreadPoolExecutor(3) as pool:
        assert all(pool.map(ask, range(3)))
    assert most == [1, 1, 1]


def test_the_run_makes_the_view_as_tall_as_the_card_and_takes_it_at_two_pixels():
    calls: list[tuple[str, dict]] = []

    class Pipe:
        dropped = 0
        max_message_bytes = 0

        def call(self, method, params, *, session="", deadline):
            calls.append((method, json.loads(json.dumps(params))))
            if method == "Runtime.evaluate":
                return {"result": {"value": {"height": 460, "phone": 90}}}
            return {"data": ""}

    shot = dashboard_verify.Shot(367, "window.measured")
    document = dashboard_verify._Document("", -1, 0)
    run = dashboard_verify._Run(Pipe(), document, 0.0, shot=shot)
    assert run._fit(shot)["phone"] == 90
    assert not run._picture().png
    view = next(p for m, p in calls if m == "Emulation.setDeviceMetricsOverride")
    assert (view["width"], view["height"], view["deviceScaleFactor"]) == (367, 460, 2)
    assert dashboard_verify._VIEWPORT["height"] == 800
