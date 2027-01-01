"""A Bot's recommendations: the store, the checks C1-C7, the owner's answers, the routes.

The gateway decides what is kept, never the model: a candidate is kept only when
every check holds (C1-C6) and the model marked it high confidence (C7, needed and
never enough). At most three are kept per ask, six a day, and six stay open. The
tool is admitted only inside an ask, which a Heartbeat wake opens at most once per
four hours.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import member_recommendations as store
from kiro_crew import recommendation_scoring
from kiro_crew.config.loader import config_path

SLUG = MEMBER = "ada"
NOW = 1_800_000_000.0


def _owned(**over: Any) -> dict[str, dict[str, Any]]:
    """Evidence this Bot owns: fresh goal, behind key result, open work item."""
    found = {
        "goal:g00000001": {"kind": "goal", "id": "g00000001", "updated_at": NOW, "holds": True},
        "key_result:k00000001": {
            "kind": "key_result",
            "id": "k00000001",
            "updated_at": NOW - 3600,
            "holds": True,
        },
        "work_item:it_1": {"kind": "work_item", "id": "it_1", "updated_at": NOW, "holds": True},
    }
    found.update(over)
    return found


def _resolver(found: dict[str, dict[str, Any]]):
    def resolve(pointer):
        return found.get(f"{pointer['kind']}:{pointer['id']}")

    return resolve


def _candidate(n: int = 0, **over: Any) -> dict[str, Any]:
    c = {
        "kind": "task",
        "title": f"Fix the flaky login test {'abcdefghij'[n]}",
        "why": "It failed twice this week and blocks the goal.",
        "prompt": "Find and fix the flaky login test.",
        "done_when": "The login test passes ten runs in a row.",
        "effort": "small",
        "confidence": "high",
        "evidence": [{"kind": "goal", "id": "g00000001"}, {"kind": "work_item", "id": "it_1"}],
    }
    c.update(over)
    return c


@pytest.fixture(autouse=True)
def _no_ask_gap(_floor_monkeypatch):
    """Most cases open one ask after another; the spacing has its own case."""
    _floor_monkeypatch.setattr(store, "_now", lambda: NOW)
    _floor_monkeypatch.setattr(store, "ASK_GAP_SECS", 0)  # flake-ok: a spacing constant, not a wait


def _propose(candidates, found=None) -> dict[str, Any]:
    assert store.open_ask(SLUG, MEMBER)
    return store.propose(SLUG, MEMBER, candidates, _resolver(_owned() if found is None else found))


class TestChecks:
    def test_a_candidate_passing_every_check_is_kept_open(self):
        out = _propose([_candidate()])
        assert [r["status"] for r in out["kept"]] == ["open"]
        assert out["kept"][0]["goal_ref"] == "g00000001"
        assert store.read(SLUG, MEMBER)["open"] == 1

    @pytest.mark.parametrize(
        "supplied, expected", [("k00000001", "k00000001"), ("other", "g00000001")]
    )
    def test_goal_ref_must_be_one_of_the_resolved_goal_pointers(self, supplied, expected):
        evidence = [{"kind": "goal", "id": "g00000001"}, {"kind": "key_result", "id": "k00000001"}]
        out = _propose([_candidate(evidence=evidence, goal_ref=supplied)])
        assert out["kept"][0]["goal_ref"] == expected

    @pytest.mark.parametrize(
        "over, reason",
        [
            ({"evidence": [{"kind": "goal", "id": "g00000001"}]}, store.DROP_EVIDENCE),
            (
                {"evidence": [{"kind": "goal", "id": "g00000001"}, {"kind": "goal", "id": "gx"}]},
                store.DROP_EVIDENCE,
            ),
            ({"prompt": ""}, store.DROP_SCHEMA),
            ({"done_when": ""}, store.DROP_SCHEMA),
            ({"prompt": "x" * (store.PROMPT_MAX + 1)}, store.DROP_SCHEMA),
            ({"confidence": "medium"}, store.DROP_NOT_HIGH),
        ],
        ids=["c1-one-pointer", "c1-not-owned", "c6-no-prompt", "c6-no-done", "c6-long", "c7"],
    )
    def test_each_check_alone_drops_the_candidate(self, over, reason):
        out = _propose([_candidate(**over)])
        assert out["kept"] == [] and out["dropped"] == {reason: 1}

    def test_c2_no_pointer_from_the_last_seven_days(self):
        old = NOW - 8 * store.DAY
        found = _owned(
            **{
                "goal:g00000001": {
                    "kind": "goal",
                    "id": "g00000001",
                    "updated_at": old,
                    "holds": True,
                },
                "work_item:it_1": {
                    "kind": "work_item",
                    "id": "it_1",
                    "updated_at": old,
                    "holds": True,
                },
            }
        )
        assert _propose([_candidate()], found)["dropped"] == {store.DROP_STALE: 1}

    def test_c4_a_pointer_that_no_longer_holds(self):
        found = _owned(
            **{
                "work_item:it_1": {
                    "kind": "work_item",
                    "id": "it_1",
                    "updated_at": NOW,
                    "holds": False,
                }
            }
        )
        assert _propose([_candidate()], found)["dropped"] == {store.DROP_NO_LONGER_HOLDS: 1}

    def test_another_bots_ids_fail_c1(self):
        assert _propose([_candidate()], {})["dropped"] == {store.DROP_EVIDENCE: 1}

    def test_c7_alone_never_keeps_one(self):
        out = _propose([_candidate(evidence=[])])
        assert out["kept"] == []


class TestCaps:
    def test_at_most_three_kept_per_wake_best_ranked_first(self):
        cands = [_candidate(n, effort="large") for n in range(4)] + [_candidate(4)]
        out = _propose(cands)
        assert len(out["kept"]) == 3
        assert out["dropped"] == {store.DROP_RANKED_OUT: 2}
        assert out["kept"][0]["title"].endswith("e")  # the small one ranks first

    def test_no_ask_opens_once_six_wait(self):
        for wave in range(2):
            _propose([_candidate(wave * 3 + i) for i in range(3)])
        assert store.open_ask(SLUG, MEMBER) is None

    def test_at_most_six_kept_a_day(self):
        for batch in ((0, 1, 2), (3, 4)):
            for rec in _propose([_candidate(i) for i in batch])["kept"]:
                store.act(SLUG, MEMBER, rec["id"], "dismiss", by="owner", reason="wrong")
        out = _propose([_candidate(5), _candidate(6)])
        assert out["dropped"] == {store.DROP_DAILY_CAP: 1}
        assert store.read(SLUG, MEMBER)["kept_today"] == 6
        assert store.open_ask(SLUG, MEMBER) is None

    def test_the_open_cap_lowers_what_one_ask_keeps(self):
        _propose([_candidate(i) for i in range(3)])
        _propose([_candidate(3), _candidate(4)])
        out = _propose([_candidate(5), _candidate(6)])
        assert len(out["kept"]) == 1 and out["dropped"] == {store.DROP_FULL: 1}

    def test_each_candidate_is_named_kept_or_dropped(self):
        out = _propose([_candidate(), _candidate(1, confidence="low")])
        assert [r["outcome"] for r in out["results"]] == ["kept", "dropped"]
        assert out["results"][1]["reason"] == store.DROP_NOT_HIGH

    def test_none_qualified_keeps_nothing(self):
        out = _propose([_candidate(confidence="low")])
        assert out["kept"] == []
        assert store.read(SLUG, MEMBER)["last_ask"]["result"] == "none_qualified"


class TestAsk:
    def test_no_ask_is_refused_and_counted(self):
        with pytest.raises(store.RecommendationError) as exc:
            store.propose(SLUG, MEMBER, [_candidate()], _resolver(_owned()))
        assert exc.value.code == "no_ask"
        assert store._read(SLUG, MEMBER)["no_ask"] == 1

    def test_one_call_per_ask(self):
        _propose([_candidate()])
        with pytest.raises(store.RecommendationError) as exc:
            store.propose(SLUG, MEMBER, [_candidate(1)], _resolver(_owned()))
        assert exc.value.code == "ask_already_used"

    def test_an_ask_past_its_window_is_closed(self):
        store.open_ask(SLUG, MEMBER)
        later = NOW + store.ASK_WINDOW_SECS + 1
        with patch.object(store, "_now", return_value=later):
            assert store.read(SLUG, MEMBER)["last_ask"]["result"] == "none_proposed"
            with pytest.raises(store.RecommendationError) as exc:
                store.propose(SLUG, MEMBER, [_candidate()], _resolver(_owned()))
            assert store.read(SLUG, MEMBER)["last_ask"]["result"] == "none_proposed"
        assert exc.value.code == "no_ask"

    def test_asks_are_four_hours_apart(self, monkeypatch):
        monkeypatch.setattr(
            store, "ASK_GAP_SECS", 4 * 3600
        )  # flake-ok: a spacing constant, not a wait
        assert store.open_ask(SLUG, MEMBER)
        assert store.open_ask(SLUG, MEMBER) is None
        with patch.object(store, "_now", return_value=NOW + 4 * 3600 + 1):
            assert store.open_ask(SLUG, MEMBER)

    def test_the_next_fire_closes_an_unanswered_ask(self):
        store.open_ask(SLUG, MEMBER)
        store.open_ask(SLUG, MEMBER)
        asks = store._read(SLUG, MEMBER)["asks"]
        assert [a["result"] for a in asks] == ["none_proposed", "open"]


class TestDedupe:
    def test_a_match_with_an_open_one_is_merged_not_kept_twice(self):
        first = _propose([_candidate()])["kept"][0]
        out = _propose([_candidate()])
        assert out["merged"] == [first["id"]] and out["kept"] == []
        assert store.read(SLUG, MEMBER)["last_ask"]["result"] == "merged"
        assert store.read(SLUG, MEMBER)["open"] == 1

    def test_a_dismissed_one_is_not_offered_again(self):
        rec = _propose([_candidate()])["kept"][0]
        store.act(SLUG, MEMBER, rec["id"], "dismiss", by="owner", reason="not_useful")
        assert _propose([_candidate()])["dropped"] == {store.DROP_DUPLICATE: 1}

    def test_three_not_this_kind_mute_the_kind(self):
        for n in range(3):
            rec = _propose([_candidate(n)])["kept"][0]
            store.act(SLUG, MEMBER, rec["id"], "dismiss", by="owner", reason="not_this_kind")
        assert store.read(SLUG, MEMBER)["muted"] == ["task"]
        assert _propose([_candidate(5)])["dropped"] == {store.DROP_MUTED: 1}

    def test_dedupe_key_ignores_numbers_and_stop_words(self):
        a = store.dedupe_key({"kind": "task", "title": "Fix the 3 tests", "evidence": []})
        b = store.dedupe_key({"kind": "task", "title": "fix 12 tests", "evidence": []})
        assert a == b


class TestAnswers:
    def test_accept_then_helped(self):
        rec = _propose([_candidate()])["kept"][0]
        saved = store.act(SLUG, MEMBER, rec["id"], "accept", by="owner", linked_session="s1")
        assert saved["status"] == "accepted" and saved["status_by"] == "owner"
        assert store.act(SLUG, MEMBER, rec["id"], "helped", by="owner")["status"] == "helped"

    def test_a_second_answer_from_another_tab_is_refused(self):
        rec = _propose([_candidate()])["kept"][0]
        store.act(SLUG, MEMBER, rec["id"], "accept", by="owner")
        with pytest.raises(store.RecommendationError) as exc:
            store.act(SLUG, MEMBER, rec["id"], "dismiss", by="owner", reason="wrong")
        assert exc.value.code == "changed_meanwhile"

    def test_a_dismissal_needs_a_fixed_reason(self):
        rec = _propose([_candidate()])["kept"][0]
        with pytest.raises(store.RecommendationError) as exc:
            store.act(SLUG, MEMBER, rec["id"], "dismiss", by="owner", reason="meh")
        assert exc.value.code == "invalid_reason"

    def test_reopen_after_a_failed_send(self):
        rec = _propose([_candidate()])["kept"][0]
        store.act(SLUG, MEMBER, rec["id"], "accept", by="owner")
        assert store.act(SLUG, MEMBER, rec["id"], "reopen", by="owner")["status"] == "open"

    def test_later_waits_seven_days_then_opens(self):
        rec = _propose([_candidate()])["kept"][0]
        store.act(SLUG, MEMBER, rec["id"], "later", by="owner")
        with patch.object(store, "_now", return_value=NOW + store.LATER_SECS + 1):
            assert store.read(SLUG, MEMBER)["records"][0]["status"] == "open"

    def test_a_later_one_gets_fourteen_days_again_from_its_return(self):
        rec = _propose([_candidate()])["kept"][0]
        store.act(SLUG, MEMBER, rec["id"], "later", by="owner")
        back = NOW + store.LATER_SECS + 1
        with patch.object(store, "_now", return_value=back):
            assert store.read(SLUG, MEMBER)["records"][0]["status"] == "open"
        with patch.object(store, "_now", return_value=back + store.DAY):
            saved = store.act(SLUG, MEMBER, rec["id"], "accept", by="owner")
        assert saved["status"] == "accepted"

    def test_a_later_one_read_long_after_its_return_is_expired(self):
        rec = _propose([_candidate()])["kept"][0]
        store.act(SLUG, MEMBER, rec["id"], "later", by="owner")
        late = NOW + store.LATER_SECS + store.OPEN_EXPIRES_SECS + 60
        with patch.object(store, "_now", return_value=late):
            assert store.read(SLUG, MEMBER)["records"][0]["status"] == "expired"

    def test_read_shows_expiry_without_writing_and_next_write_prunes(self):
        _propose([_candidate()])
        path = store.record_path(SLUG)
        original = path.read_bytes()
        expires = NOW + store.OPEN_EXPIRES_SECS
        with patch.object(store, "_now", return_value=expires + 1):
            record = store.read(SLUG, MEMBER)["records"][0]
            assert (record["status"], record["status_at"]) == ("expired", expires)
        with patch.object(store, "_now", return_value=expires + store.ANSWERED_KEEP_SECS):
            assert store.read(SLUG, MEMBER)["records"] == []
            assert path.read_bytes() == original
            assert store.open_ask(SLUG, MEMBER)
            assert json.loads(path.read_bytes())["records"] == []

    def test_answered_ones_go_after_ninety_days(self):
        rec = _propose([_candidate()])["kept"][0]
        store.act(SLUG, MEMBER, rec["id"], "dismiss", by="owner", reason="wrong")
        with patch.object(store, "_now", return_value=NOW + store.ANSWERED_KEEP_SECS + 1):
            assert store.read(SLUG, MEMBER)["records"] == []


class TestStorage:
    def test_an_unreadable_file_is_never_written_over(self):
        path = store.record_path(SLUG)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(store.RecommendationsUnreadable):
            store.propose(SLUG, MEMBER, [_candidate()], _resolver(_owned()))
        assert path.read_text(encoding="utf-8") == "{not json"

    def test_a_credential_in_the_text_is_scrubbed(self):
        from kiro_crew.testing.synthetic_credentials import github_classic

        secret = github_classic(seed=7)
        out = _propose([_candidate(why=f"The key {secret} leaked.")])
        assert secret not in out["kept"][0]["why"]

    def test_a_non_string_action_is_refused_not_a_crash(self):
        rec = _propose([_candidate()])["kept"][0]
        with pytest.raises(store.RecommendationError) as exc:
            store.act(SLUG, MEMBER, rec["id"], ["accept"], by="owner")
        assert exc.value.code == "invalid_action"

    def test_the_record_sits_in_the_gateway_only_leaf(self):
        _propose([_candidate()])
        path = store.record_path(SLUG)
        assert "member-records" in path.parts and path.exists()

    def test_a_renamed_bot_keeps_its_list_by_its_stable_id(self):
        _propose([_candidate()])
        with patch("kiro_crew.members._stable_member_slug", return_value=True):
            store.open_ask(SLUG, MEMBER)  # writes the stable id
        data = json.loads(store.record_path(SLUG).read_text(encoding="utf-8"))
        assert data["member_id"] == SLUG
        assert len(store.read(SLUG, "ada-renamed")["records"]) == 1

    def test_another_bots_file_reads_as_none(self):
        _propose([_candidate()])
        path = store.record_path(SLUG)
        original = path.read_bytes()
        assert store.read(SLUG, "someone-else")["records"] == []
        with pytest.raises(store.RecommendationsUnreadable):
            store.open_ask(SLUG, "someone-else")
        assert path.read_bytes() == original


class TestScoring:
    def test_the_ranking_is_a_pure_function(self):
        ev = [{"kind": "goal", "updated_at": NOW}, {"kind": "work_item", "updated_at": NOW}]
        small = recommendation_scoring.score({"effort": "small", "kind": "task"}, ev, [], now=NOW)
        large = recommendation_scoring.score({"effort": "large", "kind": "task"}, ev, [], now=NOW)
        assert small == large + 1 == 4


# ── routes ──


def _preview(on: bool) -> None:
    path = config_path()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data.setdefault("dashboard", {}).setdefault("feature_previews", {})["bot_recommendations"] = on
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _app() -> web.Application:
    from kiro_crew.dashboard.handlers import member_recommendations as h

    app = web.Application()
    app["state"] = None
    app.router.add_get("/api/members/{slug}/recommendations", h.api_member_recommendations_get)
    app.router.add_post(
        "/api/members/{slug}/recommendations/{rec_id}", h.api_member_recommendation_act
    )
    app.router.add_post(
        "/api/member/self/recommendations/propose", h.api_member_self_recommendation_propose
    )
    return app


def _owner(admitted: bool = True):
    async def answer(_request, _op, member, *, write):
        if not admitted:
            return web.json_response({"error": "owner only"}, status=403)
        return SLUG, MEMBER, None

    return patch(
        "kiro_crew.dashboard.handlers.member_goals._owner_member", new=AsyncMock(side_effect=answer)
    )


def _agent():
    return patch(
        "kiro_crew.dashboard.handlers.member_goals._agent_member",
        new=AsyncMock(return_value=("sk", SLUG, MEMBER)),
    )


@contextmanager
def _heartbeat(on: bool, *, scheduled: bool = True):
    """The stored switch *on*, and whether its schedule runs (paused: not)."""
    live = {"heartbeat"} if scheduled else set()
    with (
        patch(
            "kiro_crew.member_goals.read_goals",
            return_value={"schedules": {"heartbeat": on}, "goals": [], "key_results": []},
        ),
        patch(
            "kiro_crew.dashboard.handlers.member_goals._scheduled_cadences",
            new=AsyncMock(return_value=live),
        ),
    ):
        yield


class TestRoutes:
    @pytest.mark.asyncio
    async def test_bell_localizes_its_title_and_preserves_recommendation_titles(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        from kiro_crew.dashboard.handlers.member_recommendations import _notify_kept

        bus = Mock()
        request = SimpleNamespace(app={"state": SimpleNamespace(notification_bus=bus)})
        await _notify_kept(
            request, "sk", SLUG, "Bot A", "Ada", [{"title": "First"}, {"title": "Next"}]
        )
        note = bus.push.call_args.args[0]
        assert note.i18n == {"id": "bot_recommendations", "params": {"name": "Ada", "count": 2}}
        assert note.body == "First\nNext" and note.url == "/members?member=Bot%20A"

    @pytest.mark.asyncio
    async def test_every_route_is_404_with_the_preview_off(self):
        _preview(False)
        async with TestClient(TestServer(_app())) as client:
            for resp in (
                await client.get(f"/api/members/{SLUG}/recommendations?member={MEMBER}"),
                await client.post(f"/api/members/{SLUG}/recommendations/r0000000000", json={}),
                await client.post("/api/member/self/recommendations/propose", json={}),
            ):
                assert resp.status == 404
                assert (await resp.json())["code"] == "recommendations_preview_off"

    @pytest.mark.asyncio
    async def test_the_owner_reads_and_answers(self):
        _preview(True)
        rec = _propose([_candidate()])["kept"][0]
        with _owner(), _heartbeat(True):
            async with TestClient(TestServer(_app())) as client:
                got = await client.get(f"/api/members/{SLUG}/recommendations?member={MEMBER}")
                body = await got.json()
                assert got.status == 200 and body["heartbeat"] is True
                assert [r["id"] for r in body["records"]] == [rec["id"]]
                act = await client.post(
                    f"/api/members/{SLUG}/recommendations/{rec['id']}",
                    json={"member": MEMBER, "action": "accept"},
                )
                assert act.status == 200
                assert (await act.json())["record"]["status"] == "accepted"
                again = await client.post(
                    f"/api/members/{SLUG}/recommendations/{rec['id']}",
                    json={"member": MEMBER, "action": "accept"},
                )
                assert again.status == 409

    @pytest.mark.asyncio
    async def test_a_write_the_owner_gate_refuses_changes_nothing(self):
        _preview(True)
        rec = _propose([_candidate()])["kept"][0]
        with _owner(admitted=False):
            async with TestClient(TestServer(_app())) as client:
                act = await client.post(
                    f"/api/members/{SLUG}/recommendations/{rec['id']}",
                    json={"member": MEMBER, "action": "accept"},
                )
                assert act.status == 403
        assert store.read(SLUG, MEMBER)["records"][0]["status"] == "open"

    @pytest.mark.asyncio
    async def test_the_tool_is_refused_while_the_heartbeat_is_off(self):
        _preview(True)
        store.open_ask(SLUG, MEMBER)
        with _agent(), _heartbeat(False):
            async with TestClient(TestServer(_app())) as client:
                resp = await client.post(
                    "/api/member/self/recommendations/propose",
                    json={"candidates": [_candidate()]},
                )
                assert resp.status == 409
                assert (await resp.json())["code"] == "heartbeat_off"

    @pytest.mark.asyncio
    async def test_the_tool_keeps_what_passes_inside_a_wake(self):
        _preview(True)
        store.open_ask(SLUG, MEMBER)
        resolver = _resolver(_owned())
        with (
            _agent(),
            _heartbeat(True),
            patch("kiro_crew.recommendation_evidence.for_bot", return_value=resolver),
        ):
            async with TestClient(TestServer(_app())) as client:
                resp = await client.post(
                    "/api/member/self/recommendations/propose",
                    json={"candidates": [_candidate(), _candidate(1, confidence="low")]},
                )
                body = await resp.json()
                assert resp.status == 200
                assert len(body["kept"]) == 1 and body["dropped"] == {"not_high_confidence": 1}


class TestPausedHeartbeat:
    @pytest.mark.asyncio
    async def test_a_paused_heartbeat_reads_off_and_refuses_the_tool(self):
        _preview(True)
        store.open_ask(SLUG, MEMBER)
        with _agent(), _owner(), _heartbeat(True, scheduled=False):
            async with TestClient(TestServer(_app())) as client:
                got = await client.get(f"/api/members/{SLUG}/recommendations?member={MEMBER}")
                assert (await got.json())["heartbeat"] is False
                resp = await client.post(
                    "/api/member/self/recommendations/propose",
                    json={"candidates": [_candidate()]},
                )
                assert resp.status == 409


class TestHeartbeatSide:
    @pytest.mark.asyncio
    async def test_a_gate_pass_opens_the_wakes_ask(self):
        from kiro_crew.dashboard import recommendation_heartbeat

        _preview(True)
        rec = {"schedules": {"heartbeat": True}}
        await recommendation_heartbeat.after_gate(
            None, slug=SLUG, member=MEMBER, slot_key="", rec=rec, changes=("goals",)
        )
        assert store.read(SLUG, MEMBER)["last_ask"]["result"] == "open"

    @pytest.mark.asyncio
    async def test_nothing_opens_with_the_preview_or_heartbeat_off(self):
        from kiro_crew.dashboard import recommendation_heartbeat

        for preview, heartbeat in ((False, True), (True, False)):
            _preview(preview)
            await recommendation_heartbeat.after_gate(
                None,
                slug=SLUG,
                member=MEMBER,
                slot_key="",
                rec={"schedules": {"heartbeat": heartbeat}},
                changes=("first",),
            )
        assert store.read(SLUG, MEMBER)["last_ask"] is None


class TestTeammate:
    @pytest.mark.asyncio
    async def test_a_shared_crew_teammate_answers_and_is_recorded(self):
        _preview(True)
        rec = _propose([_candidate()])["kept"][0]
        with (
            _owner(),
            patch(
                "kiro_crew.shared_crew.teammate_access.is_shared_crew_teammate",
                return_value=True,
            ),
        ):
            async with TestClient(TestServer(_app())) as client:
                act = await client.post(
                    f"/api/members/{SLUG}/recommendations/{rec['id']}",
                    json={"member": MEMBER, "action": "later"},
                )
                assert act.status == 200
                assert (await act.json())["record"]["status_by"] == "teammate"


class TestEvidence:
    @pytest.mark.parametrize(
        "current,target,behind", [("-5%", "-10%", True), ("-10%", "-10%", False), ("-1", "0", True)]
    )
    def test_nonpositive_targets_require_text_match(self, current, target, behind):
        from kiro_crew import recommendation_evidence

        assert recommendation_evidence._behind({"current": current, "target": target}) is behind

    def test_own_goals_and_key_results_resolve_and_others_do_not(self):
        from kiro_crew import recommendation_evidence

        goals = {
            "goals": [{"id": "g00000001", "created_at": NOW, "updated_at": NOW}],
            "key_results": [
                {"id": "k00000001", "current": "3", "target": "10", "updated_at": NOW},
                {"id": "k00000002", "current": "yes", "target": "Yes", "updated_at": NOW},
                {"id": "k00000003", "current": "12", "target": "10", "updated_at": NOW},
                {"id": "k00000004", "current": "95%", "target": "90%", "updated_at": NOW},
                {"id": "k00000005", "current": "-12%", "target": "-10%", "updated_at": NOW},
            ],
        }
        with patch("kiro_crew.member_goals.read_goals", return_value=goals):
            resolve = recommendation_evidence.for_bot(SLUG, MEMBER, "")
            assert resolve({"kind": "goal", "id": "g00000001"})["holds"] is True
            assert resolve({"kind": "key_result", "id": "k00000001"})["holds"] is True
            assert resolve({"kind": "key_result", "id": "k00000002"})["holds"] is False
            # Past its target is met, as the Goals view reads it.
            assert resolve({"kind": "key_result", "id": "k00000003"})["holds"] is False
            assert resolve({"kind": "key_result", "id": "k00000004"})["holds"] is False
            assert resolve({"kind": "key_result", "id": "k00000005"})["holds"] is False
            assert resolve({"kind": "goal", "id": "g99999999"}) is None
            # No thread, so no ledger of its own: a work item never resolves.
            assert resolve({"kind": "work_item", "id": "it_1"}) is None


class TestListing:
    def test_the_tool_is_listed_only_with_the_preview_on(self):
        from kiro_crew import mcp_mate_tool_list

        _preview(False)
        assert "recommendation_propose" not in {t["name"] for t in mcp_mate_tool_list._list_tools()}
        _preview(True)
        names = {t["name"] for t in mcp_mate_tool_list._list_tools()}
        assert "recommendation_propose" in names
