"""Code-channel PR tabs, as Slack's "Using PR tabs in code channels" guide has them.

Slack counts pull request views apart from the other views (ten of them), lists
every view in ``session_views``, and names its own answers for a channel whose PR
tabs are full, a PR on another host, a link it could not update, a key two view
types share and a view another agent bot owns. One test per rule, on the fake
Slack views API.
"""

from __future__ import annotations

from typing import Any

import pytest
from slack_code_channel_view_tabs_helpers import (  # noqa: F401 - fixtures by name
    CH,
    PR_URL,
    SESSION,
    _bind,
    _calls,
    _link,
    _row,
    _set_views,
    _v,
    env_fixture,
    no_host_dns_fixture,
)

from kiro_crew.slack.code_channels import board, surface, tabs, tools, views
from kiro_crew.slack.code_channels.board import model
from kiro_crew.slack.code_channels.surface_store import store as surface_store

SET_VIEW = "agents.conversations.setView"
REMOVE_VIEW = "agents.conversations.removeView"
LIST_VIEWS = "agents.conversations.listViews"


def _pr(n: int, state: str = "open") -> tabs.PrRef:
    return tabs.PrRef(n, PR_URL.format(n=n), state)


def _held_tab(n: int) -> dict[str, str]:
    """A PR tab this gateway recorded opening, with the URL it shows."""
    return _v(f"pr-{n}", "pull_request", "1") | {"url": PR_URL.format(n=n)}


def _others(count: int) -> list[dict[str, str]]:
    """Views Slack lists that are not ours (another app's)."""
    return [{"view_id": f"Vtheirs{n}"} for n in range(count)]


@pytest.fixture(name="armed")
def armed_fixture(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Every refresh a tab's hold arms on the board's timer, recorded and not run."""
    armed: list[tuple[str, Any]] = []
    monkeypatch.setattr(board, "_schedule", lambda ch, delay=None: armed.append((ch, delay)))
    return armed


# ── the limits ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("count", [0, 1, 3, 10, 11])
@pytest.mark.asyncio
async def test_each_open_pr_gets_a_tab_up_to_slacks_ten(env: Any, count: int) -> None:
    binding = _bind(env)
    _set_views(env)
    rows = [
        _row(f"it_{n:08d}", pr_number=n, pr_url=PR_URL.format(n=n), pr_state="open")
        for n in range(1, count + 1)
    ]
    held = await tabs.sync_pr_tabs(binding, tabs.wanted_prs(None, rows))
    newest = list(range(count, 0, -1))[:10]  # the eleventh, the oldest, gets none
    assert [c["view_key"] for c in _calls(env, SET_VIEW)] == [f"pr-{n}" for n in newest]
    assert sorted(held) == sorted(newest)
    assert _calls(env, REMOVE_VIEW) == []


@pytest.mark.asyncio
async def test_a_mix_of_states_keeps_a_tab_for_the_open_and_draft_prs_only(env: Any) -> None:
    binding = _bind(env)
    _set_views(env)
    await tabs.sync_pr_tabs(binding, [_pr(n) for n in (5, 4, 3, 2)])
    rows = [
        _row("it_00000005", pr_number=5, pr_url=PR_URL.format(n=5), pr_state="draft"),
        _row("it_00000004", pr_number=4, pr_url=PR_URL.format(n=4), pr_state="open"),
        _row("it_00000003", pr_number=3, pr_url=PR_URL.format(n=3), pr_state="merged"),
        _row("it_00000002", pr_number=2, pr_url=PR_URL.format(n=2), pr_state="closed"),
    ]
    held = await tabs.sync_pr_tabs(
        binding, tabs.wanted_prs(None, rows), settled=tabs.settled_prs(None, rows)
    )
    assert sorted(held) == [4, 5]
    assert sorted(c["view_id"] for c in _calls(env, REMOVE_VIEW)) == ["Vpr2", "Vpr3"]


@pytest.mark.parametrize("tab", ["workers", "plan"])
@pytest.mark.asyncio
async def test_a_full_channel_never_removes_a_pr_tab_to_fit_another_kind_of_tab(
    env: Any, tab: str
) -> None:
    """Slack counts PR tabs apart: removing one frees no room for the other views."""
    binding = _bind(env)
    surface_store().update(CH, views=[_held_tab(12)])
    _set_views(env, [{"view_id": "Vpr12"}] + _others(10), refuse="too_many_views", times=99)
    if tab == "workers":
        snap = model.BoardSnapshot(rows=(_row(session_key="chat-w1"),))
        assert await tabs.publish_workers(binding, snap, link_for=_link) == "failed"
    else:
        env.api.responses["conversations.canvases.create"] = {"ok": True, "canvas_id": "F9"}
        out = await tools.run_tool(
            env.state, SESSION, tools.PUBLISH_PLAN_CANVAS, {"markdown": "# P"}
        )
        assert out.ok and tools.PLAN_TAB_FULL_TEXT in out.text
    assert _calls(env, REMOVE_VIEW) == []
    assert views.recorded(surface_store().get(CH), "pr-12") is not None


@pytest.mark.asyncio
async def test_a_pr_tab_never_removes_another_kind_of_tab_to_fit(
    env: Any, armed: list[tuple[str, Any]]
) -> None:
    """Whichever "full" Slack answers a PR tab with, an agent's view stays."""
    binding = _bind(env)
    surface_store().update(CH, views=[_v("report", "html", "1")])
    _set_views(env, [{"view_id": "Vreport"}] + _others(9), refuse="too_many_views", times=99)
    assert await tabs.sync_pr_tabs(binding, [_pr(42)]) == {}
    assert _calls(env, REMOVE_VIEW) == []
    assert views.recorded(surface_store().get(CH), "report") is not None


@pytest.mark.asyncio
async def test_ten_pr_tabs_push_no_other_view_out_of_the_record(env: Any) -> None:
    """Only a recorded view is ours to update or remove: the record holds them all."""
    _bind(env)
    for n in range(1, 11):
        await views.record_view(CH, key=f"pr-{n}", view_id=f"Vpr{n}", type="pull_request")
    await views.record_view(CH, key="plan", view_id="Vplan", type="canvas")
    await views.record_view(CH, key="workers", view_id="Vworkers", type="block_kit")
    for n in range(8):  # Slack's ten other views, less Plan and Workers
        await views.record_view(CH, key=f"report-{n}", view_id=f"Vreport{n}", type="html")
    assert len(surface_store().get(CH).views) == 20


# ── Slack's PR tabs are full ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_slack_saying_its_pr_tabs_are_full_makes_an_unseen_tab_of_ours_give_way(
    env: Any, armed: list[tuple[str, Any]]
) -> None:
    """``too_many_pull_request_views``: another app's tabs count too. A tab of ours
    whose PR this pass did not see gives way to a newer PR; the write goes once more."""
    binding = _bind(env)
    surface_store().update(CH, views=[_held_tab(12)])
    _set_views(env, [{"view_id": "Vpr12"}] + _others(9), refuse="too_many_pull_request_views")
    held = await tabs.sync_pr_tabs(binding, [_pr(40)])
    assert _calls(env, REMOVE_VIEW) == [{"channel_id": CH, "view_id": "Vpr12"}]
    assert [c["view_key"] for c in _calls(env, SET_VIEW)] == ["pr-40", "pr-40"]
    assert held == {40: "Vpr40"}


@pytest.mark.asyncio
async def test_a_tab_another_bot_owns_makes_no_room_and_is_not_tried_again(
    env: Any, armed: list[tuple[str, Any]]
) -> None:
    binding = _bind(env)
    surface_store().update(CH, views=[_held_tab(12), _held_tab(20)])
    listed = [{"view_id": "Vpr12"}, {"view_id": "Vpr20"}] + _others(9)

    def set_view(body: dict[str, Any]) -> dict[str, Any]:
        if body["type"] == "pull_request":
            if any(v["view_id"] == "Vpr20" for v in listed):
                return {"ok": False, "error": "too_many_pull_request_views"}
            view_id = "V" + body["view_key"].replace("-", "")
            listed.append({"view_id": view_id})
            return {"ok": True, "view_id": view_id}
        return {"ok": True, "view_id": "Vother"}

    def remove_view(body: dict[str, Any]) -> dict[str, Any]:
        if body["view_id"] == "Vpr12":
            return {"ok": False, "error": "not_view_owner"}
        listed[:] = [v for v in listed if v["view_id"] != body["view_id"]]
        return {"ok": True}

    env.api.responses[SET_VIEW] = set_view
    env.api.responses[REMOVE_VIEW] = remove_view
    env.api.responses[LIST_VIEWS] = lambda _body: {"ok": True, "session_views": list(listed)}
    assert await tabs.sync_pr_tabs(binding, [_pr(40)]) == {40: "Vpr40"}
    assert _calls(env, REMOVE_VIEW) == [
        {"channel_id": CH, "view_id": "Vpr12"},
        {"channel_id": CH, "view_id": "Vpr20"},
    ]
    assert [c["view_key"] for c in _calls(env, SET_VIEW)] == ["pr-40", "pr-40"]
    assert views.recorded(surface_store().get(CH), "pr-12") is None
    env.clock.now += tabs.RELIST_SECS + 1
    assert await tabs.sync_pr_tabs(binding, [_pr(40)]) == {40: "Vpr40"}
    assert [c["view_id"] for c in _calls(env, REMOVE_VIEW)].count("Vpr12") == 1


@pytest.mark.asyncio
async def test_with_no_tab_to_give_way_a_full_channel_is_held_and_said_once(
    env: Any, caplog: Any, armed: list[tuple[str, Any]]
) -> None:
    """Only a tab for an OLDER PR gives way, and never a wanted one: with neither,
    the new PR waits out the full-channel window and the log says so once."""
    binding = _bind(env)
    surface_store().update(CH, views=[_held_tab(50), _held_tab(45)])
    listed = [{"view_id": "Vpr50"}, {"view_id": "Vpr45"}] + _others(8)
    _set_views(env, listed, refuse="too_many_pull_request_views", times=99)
    wanted = [_pr(45), _pr(40)]  # 45 holds its tab; 50 was not seen this pass, and is newer
    assert sorted(await tabs.sync_pr_tabs(binding, wanted)) == [45, 50]
    assert armed == [(CH, tabs.FULL_RETRY_SECS)]
    env.clock.now += tabs._RETRY_CAP_SECS + 1  # past any back-off, inside the window
    await tabs.sync_pr_tabs(binding, wanted)
    assert len(_calls(env, SET_VIEW)) == 1 and _calls(env, REMOVE_VIEW) == []
    said = "not published (too_many_pull_request_views)"
    assert sum(said in r.getMessage() for r in caplog.records) == 1
    env.clock.now += tabs.FULL_RETRY_SECS
    await tabs.sync_pr_tabs(binding, wanted)
    assert len(_calls(env, SET_VIEW)) == 2  # asked again once the window has passed


@pytest.mark.asyncio
async def test_a_workers_tab_never_gives_way_to_the_channels_own_pr(
    env: Any, armed: list[tuple[str, Any]]
) -> None:
    """The own PR's write does not ask the board's scope, so it removes no tab that does."""
    binding = _bind(env)
    _set_views(env)
    await tabs.sync_pr_tabs(binding, [_pr(12)])  # a worker's PR tab
    assert views.recorded(surface_store().get(CH), "pr-12")["origin"] == "worker"
    _set_views(env, [{"view_id": "Vpr12"}] + _others(9), refuse="too_many_pull_request_views")
    held = await tabs.sync_pr_tabs(binding, [_pr(40)], own=40)
    assert _calls(env, REMOVE_VIEW) == [] and sorted(held) == [12]


# ── reading the tabs back ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_channels_tabs_are_read_from_session_views(env: Any) -> None:
    """Slack lists every view in ``session_views``; its older ``views`` list holds
    html views only, so a PR tab read from it would look removed."""
    binding = _bind(env)
    _set_views(env)
    await tabs.sync_pr_tabs(binding, [_pr(42)])
    env.api.responses[LIST_VIEWS] = {
        "ok": True,
        "views": [{"view_id": "Vreport", "view_key": "report"}],
        "session_views": [
            {"view_id": "Vreport", "type": "html", "view_key": "report"},
            {"view_id": "code", "type": "diff"},
            {
                "view_id": "Vpr42",
                "type": "pull_request",
                "view_key": "pr-42",
                "pr_url": PR_URL.format(n=42),
            },
        ],
    }
    listed = await surface.client().list_views(CH)
    assert [v["view_id"] for v in listed] == ["Vreport", "code", "Vpr42"]
    env.clock.now += tabs.RELIST_SECS + 1
    assert await tabs.sync_pr_tabs(binding, [_pr(42)]) == {42: "Vpr42"}
    assert len(_calls(env, SET_VIEW)) == 1  # still listed: not written a second time


# ── the answers the guide names ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_pr_on_another_host_is_not_sent_again(
    env: Any, caplog: Any, armed: list[tuple[str, Any]]
) -> None:
    binding = _bind(env)
    env.api.responses[SET_VIEW] = {"ok": False, "error": "unsupported_pr_host"}
    wanted = [tabs.PrRef(42, "https://git.example.com/acme/widgets/pull/42", "open")]
    for _ in range(3):
        assert await tabs.sync_pr_tabs(binding, wanted) == {}
        env.clock.now += tabs._RETRY_CAP_SECS + 1  # past any back-off
    assert len(_calls(env, SET_VIEW)) == 1 and armed == []
    said = "not published (unsupported_pr_host)"
    assert sum(said in r.getMessage() for r in caplog.records) == 1


@pytest.mark.asyncio
async def test_a_link_slack_could_not_update_repeats_the_same_call_a_bounded_number_of_times(
    env: Any, armed: list[tuple[str, Any]]
) -> None:
    """``pr_link_failed``: Slack saved the view and asks for the same call again."""
    binding = _bind(env)
    env.api.responses[SET_VIEW] = {"ok": False, "error": "pr_link_failed"}
    for _ in range(12):
        await tabs.sync_pr_tabs(binding, [_pr(42)])
        env.clock.now += tabs._RETRY_CAP_SECS + 1  # each pass is past the back-off
    sent = _calls(env, SET_VIEW)
    assert len(sent) == tabs._RETRY_MAX_EXPONENT + 2  # the call, then five repeats
    assert all(body == sent[0] for body in sent)  # the same call each time
    assert len(armed) == len(sent) - 1  # the last answer arms no further refresh


@pytest.mark.asyncio
async def test_a_pr_tab_github_cannot_load_yet_is_saved_and_not_sent_again(
    env: Any, armed: list[tuple[str, Any]]
) -> None:
    """``github_not_connected`` is a warning on an ``ok`` answer: the tab is there
    (it loads once the Slack Code GitHub App is approved) and nothing is retried."""
    binding = _bind(env)
    env.api.responses[SET_VIEW] = {
        "ok": True,
        "view_id": "Vpr42",
        "warning": "github_not_connected",
        "response_metadata": {"warnings": ["github_not_connected"]},
    }
    env.api.responses[LIST_VIEWS] = {"ok": True, "views": [{"view_id": "Vpr42"}]}
    for _ in range(3):
        assert await tabs.sync_pr_tabs(binding, [_pr(42)]) == {42: "Vpr42"}
        env.clock.now += tabs._RETRY_CAP_SECS + 1
    assert len(_calls(env, SET_VIEW)) == 1 and armed == []


@pytest.mark.asyncio
async def test_a_key_two_view_types_share_is_removed_by_the_pr_views_id(
    env: Any, armed: list[tuple[str, Any]]
) -> None:
    """``ambiguous_view_key``: by key Slack removes nothing, so the PR view of that
    key is taken from Slack's list and removed by its id."""
    binding = _bind(env)
    listed = [
        {"view_id": "Vhtml", "type": "html", "view_key": "pr-12"},
        {"view_id": "Vprtab", "type": "pull_request", "view_key": "pr-12"},
    ]

    def remove_view(body: dict[str, Any]) -> dict[str, Any]:
        if "view_key" in body:
            return {"ok": False, "error": "ambiguous_view_key"}
        listed[:] = [v for v in listed if v["view_id"] != body["view_id"]]
        return {"ok": True}

    env.api.responses[REMOVE_VIEW] = remove_view
    env.api.responses[LIST_VIEWS] = lambda _body: {"ok": True, "session_views": list(listed)}
    # PR 12's tab is up but the record never got it; PR 12 is then seen merged.
    for _ in range(2):
        await tabs.sync_pr_tabs(binding, [], settled={12}, own=12)
        env.clock.now += tabs._RETRY_CAP_SECS + 1
    assert _calls(env, REMOVE_VIEW) == [
        {"channel_id": CH, "view_key": "pr-12"},
        {"channel_id": CH, "view_id": "Vprtab"},
    ]
    assert [v["view_id"] for v in listed] == ["Vhtml"] and armed == []


@pytest.mark.asyncio
async def test_a_tab_another_bot_owns_is_left_to_it(env: Any, armed: list[tuple[str, Any]]) -> None:
    """``not_view_owner`` on a removal: the view is its owner's. It leaves our
    record and is not asked for again."""
    binding = _bind(env)
    surface_store().update(CH, views=[_held_tab(12)])
    env.api.responses[REMOVE_VIEW] = {"ok": False, "error": "not_view_owner"}
    env.api.responses[LIST_VIEWS] = {"ok": True, "session_views": [{"view_id": "Vpr12"}]}
    for _ in range(3):
        assert await tabs.sync_pr_tabs(binding, [], settled={12}) == {}
        env.clock.now += tabs._RETRY_CAP_SECS + 1
    # Once by the id we recorded, then once by key (the record holds nothing
    # for it by then): the same answer both times, and nothing after that.
    assert _calls(env, REMOVE_VIEW) == [
        {"channel_id": CH, "view_id": "Vpr12"},
        {"channel_id": CH, "view_key": "pr-12"},
    ]
    assert views.recorded(surface_store().get(CH), "pr-12") is None and armed == []
