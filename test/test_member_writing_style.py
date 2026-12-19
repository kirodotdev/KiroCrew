"""A Bot's writing style: its record, its owner routes, where it is mounted and what it leaves.

The owner writes a profile of how they write, with up to three example lines, and turns
the Bot's switch on. The record lives under ``member-records/member-writing-style/``;
only the machine owner reads or writes it, through ``/api/members/{slug}/writing-style``.
It never enters a built prompt: the Bot's desk carries one line naming
``restyle_as_owner`` while it is in use, and the Bot's own chat mounts the tool only
then. Deleting the Bot removes the record, and no export carries it
(``docs/request-for-change/rfc-owner-writing-style.md``, Phase 1). Every profile,
example and draft here is synthetic.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import types
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import member_writing_style as ws
from kiro_crew import members as members_mod
from kiro_crew.config.loader import (
    DEGRADED_WHOLE_CONFIG,
    KiroCrewAgentConfig,
    KiroCrewConfig,
    _invalidate_config_cache,
)

ADA, BOB = "ada", "bob"
PROFILE = "Short and warm. Opens with Hi and the first name, and puts the ask first."
EXAMPLE = "Hi Sam, can we move the review to Thursday? The draft needs one more pass."
STYLE = ws.WritingStyle(enabled=True, profile=PROFILE, examples=(EXAMPLE,))


def _seed(*names: str) -> None:
    cfg = KiroCrewConfig()
    cfg.agents = {name: KiroCrewAgentConfig(kiro_agent="kirocrew") for name in names}
    cfg.save()
    _invalidate_config_cache()


def _seed_with_id(name: str, member_id: str) -> None:
    cfg = KiroCrewConfig()
    cfg.agents = {name: KiroCrewAgentConfig(member_id=member_id, kiro_agent="kirocrew")}
    cfg.save()
    _invalidate_config_cache()


def _save(name: str = ADA, style: ws.WritingStyle = STYLE) -> None:
    ws.write_writing_style(members_mod.member_slug(name), member=name, style=style)


def _write_lock_is_free() -> bool:
    """Whether another request's thread could take the record write lock right now."""
    took: list[bool] = []

    def probe() -> None:
        took.append(ws._WRITE_LOCK.acquire(blocking=False))
        if took[0]:
            ws._WRITE_LOCK.release()

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join(timeout=30)
    assert not thread.is_alive()
    return took[0]


# ── the record ──


class TestRecord:
    def test_a_bot_with_no_record_reads_as_off(self):
        _seed(ADA)
        assert ws.read_writing_style(ADA, ADA) is None

    def test_round_trip_under_the_hidden_records_leaf(self):
        _seed(ADA)
        _save()
        assert ws.read_writing_style(ADA, ADA) == STYLE
        assert ws.writing_style_path(ADA).parts[-3:-1] == ("member-records", ws.WRITING_STYLE_KIND)

    def test_each_record_change_moves_the_in_process_revision(self):
        _seed(ADA)
        start = ws.writing_style_revision(ADA)
        _save()
        after_save = ws.writing_style_revision(ADA)
        _save(style=ws.WritingStyle(enabled=False, profile=PROFILE, examples=()))
        after_turn_off = ws.writing_style_revision(ADA)
        ws.delete_writing_style(ADA)
        after_delete = ws.writing_style_revision(ADA)

        assert (after_save, after_turn_off, after_delete) == (start + 2, start + 4, start + 6)

    @pytest.mark.parametrize("operation", ["save", "delete"])
    def test_the_revision_moves_before_and_after_the_record_changes(self, monkeypatch, operation):
        _seed(ADA)
        _save()
        before, during = ws.writing_style_revision(ADA), []
        real = members_mod._persist_member_record

        def persist(*args: Any, **kwargs: Any) -> None:
            during.append(ws.writing_style_revision(ADA))
            real(*args, **kwargs)

        monkeypatch.setattr("kiro_crew.members._persist_member_record", persist)
        _save() if operation == "save" else ws.delete_writing_style(ADA)
        # While the change is in flight the record has no revision a check can match.
        assert during == [None]
        assert ws.writing_style_revision(ADA) == before + 2

    @pytest.mark.parametrize("operation", ["save", "delete"])
    def test_a_failed_record_write_moves_the_revision(self, monkeypatch, operation):
        _seed(ADA)
        if operation == "delete":
            _save()
        before = ws.writing_style_revision(ADA)

        def fail(*_args: Any, **_kwargs: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr("kiro_crew.members._persist_member_record", fail)
        with pytest.raises(OSError, match="disk full"):
            _save() if operation == "save" else ws.delete_writing_style(ADA)

        assert ws.writing_style_revision(ADA) == before + 2

    def test_the_read_is_name_scoped_across_a_slug_collision(self):
        _seed(ADA)
        ws.write_writing_style(ADA, member="Ada", style=STYLE)
        assert ws.read_writing_style(ADA, ADA) is None

    def test_a_record_with_nothing_in_it_is_deleted(self):
        _seed(ADA)
        _save()
        _save(style=ws.WritingStyle(enabled=False, profile="  ", examples=()))
        assert not ws.writing_style_path(ADA).exists()

    @pytest.mark.parametrize(
        "body",
        [
            "not json {",
            json.dumps(["a", "list"]),
            json.dumps({"member": ADA, "member_id": ADA, "profile": PROFILE * 40}),
        ],
    )
    def test_an_unreadable_record_reads_as_none_and_logs_no_text(self, body, caplog):
        _seed(ADA)
        path = ws.writing_style_path(ADA)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        with caplog.at_level(logging.DEBUG):
            assert ws.read_writing_style(ADA, ADA) is None
        assert PROFILE not in caplog.text

    @pytest.mark.parametrize(
        ("body", "code"),
        [
            ({"enabled": True}, "missing_profile"),
            ({"profile": "x", "enabled": "yes"}, "invalid_enabled"),
            ({"profile": 5}, "invalid_profile"),
            ({"profile": "x" * (ws.PROFILE_MAX_CHARS + 1)}, "profile_too_long"),
            ({"profile": "x", "examples": "one"}, "invalid_examples"),
            ({"profile": "x", "examples": [EXAMPLE] * (ws.EXAMPLES_MAX + 1)}, "too_many_examples"),
            ({"profile": "x", "examples": ["y" * (ws.EXAMPLE_MIN_CHARS - 1)]}, "example_length"),
            ({"profile": "x", "examples": ["y" * (ws.EXAMPLE_MAX_CHARS + 1)]}, "example_length"),
        ],
    )
    def test_a_value_outside_a_cap_is_refused_not_cut(self, body, code):
        with pytest.raises(ws.WritingStyleInvalid) as raised:
            ws.validate(body)
        assert raised.value.code == code

    def test_in_use_needs_the_switch_and_a_profile(self):
        assert STYLE.in_use
        assert not ws.WritingStyle(enabled=False, profile=PROFILE, examples=()).in_use
        assert not ws.WritingStyle(enabled=True, profile="  ", examples=(EXAMPLE,)).in_use


# ── the echo check ──


class TestEcho:
    def test_a_run_of_the_profile_the_draft_did_not_hold_is_an_echo(self):
        answer = "Hi Jo, " + PROFILE[10:60] + " thanks."
        assert ws.echoes_owner_text(answer, "Dear Jo, thanks.", STYLE)

    def test_a_whole_example_is_an_echo_whatever_its_case_and_spacing(self):
        answer = "Sure.\n\n" + "  ".join(EXAMPLE.upper().split())
        assert ws.echoes_owner_text(answer, "Dear Sam, please move the review.", STYLE)

    def test_an_example_shorter_than_a_run_is_checked_whole(self):
        short = ws.WritingStyle(enabled=True, profile=PROFILE, examples=("Hi, " + "x" * 30,))
        assert ws.echoes_owner_text("Note: hi, " + "x" * 30, "Dear Sam.", short)

    def test_a_profile_shorter_than_a_run_is_not_an_echo(self):
        warm = ws.WritingStyle(enabled=True, profile="Warm", examples=())
        draft = "Dear Alex, the report is late. Regards, Alex"
        assert not ws.echoes_owner_text(
            "Hi Alex, the report is late. Warm regards, Alex", draft, warm
        )

    def test_text_the_draft_already_held_is_not_an_echo(self):
        assert not ws.echoes_owner_text(EXAMPLE, EXAMPLE, STYLE)

    def test_a_rewrite_in_the_style_is_not_an_echo(self):
        answer = "Hi Sam, could we push the review to Friday? I need one more look at it."
        assert not ws.echoes_owner_text(answer, "Dear Sam, please delay the review.", STYLE)


# ── who mounts restyle_as_owner ──


def test_a_bots_worker_never_mounts_the_tool():
    from kiro_crew.mate_worker import MATE_WORKER_EXCLUDED_TOOLS

    assert "@kirocrew-mate/restyle_as_owner" in MATE_WORKER_EXCLUDED_TOOLS


# ── what a built prompt holds ──


def _builder(tmp_path):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    return ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )


def _desk_line() -> str:
    from kiro_crew import crewmate_prompts

    return crewmate_prompts.text("conductor.writing_style_line")


class TestBuiltPrompts:
    @pytest.mark.parametrize(
        "session_key",
        ["dashboard:member-ada", "dashboard:chat-1-1", "cron:job-1", "subagent:abc"],
    )
    def test_no_built_prompt_holds_the_profile_or_an_example(self, tmp_path, session_key):
        _seed(ADA)
        _save()
        built = _builder(tmp_path).build_session_context(session_key=session_key, member=ADA)
        assert PROFILE not in built and EXAMPLE not in built
        assert "Opens with Hi" not in built

    def test_the_desk_line_names_the_tool_only_while_the_style_is_in_use(self, tmp_path):
        _seed(ADA)
        builder = _builder(tmp_path)
        assert _desk_line() not in builder.build_session_context(
            session_key="dashboard:member-ada", member=ADA
        )
        _save()
        on = builder.build_session_context(session_key="dashboard:member-ada", member=ADA)
        assert _desk_line() in on and "restyle_as_owner" in on
        _save(style=ws.WritingStyle(enabled=False, profile=PROFILE, examples=()))
        off = builder.build_session_context(session_key="dashboard:member-ada", member=ADA)
        assert _desk_line() not in off


# ── Bot delete and exports ──


class TestLeaves:
    def test_deleting_the_bot_removes_the_record_and_a_new_bot_of_its_name_reads_none(self):
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        _seed(ADA, BOB)
        _save()
        cfg = KiroCrewConfig.load()
        _seed(BOB)
        report = asyncio.run(_remove_member_leftovers(ADA, cfg, "", None, "test"))
        assert ("removed", "writing style", "") in report
        assert not ws.writing_style_path(ADA).exists()
        _seed(ADA, BOB)
        assert ws.read_writing_style(members_mod.member_slug(ADA), ADA) is None

    def test_the_bot_delete_checks_the_slug_and_deletes_in_one_hold_of_the_lock(self, monkeypatch):
        # A save for a Bot that takes the slug after the check must not be the one removed.
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers
        from kiro_crew.dashboard.handlers import agents

        _seed(ADA, BOB)
        _save()
        cfg = KiroCrewConfig.load()
        _seed(BOB)
        real_claimed, real_delete = agents._member_slug_is_claimed, ws.delete_writing_style
        claims: list[bool] = []
        seen: list[tuple[bool, bool]] = []

        def claimed(slug: str, **kwargs: Any) -> bool:
            claims.append(_write_lock_is_free())
            return real_claimed(slug, **kwargs)

        def delete(*args: Any, **kwargs: Any) -> bool:
            seen.append((claims[-1], _write_lock_is_free()))
            return real_delete(*args, **kwargs)

        # The removal's functions run on the handlers module's globals, its patch surface.
        monkeypatch.setattr(agents, "_member_slug_is_claimed", claimed)
        monkeypatch.setattr(ws, "delete_writing_style", delete)
        report = asyncio.run(_remove_member_leftovers(ADA, cfg, "", None, "test"))
        assert ("removed", "writing style", "") in report
        assert seen == [(False, False)]

    def test_the_bot_delete_marks_the_change_before_its_thread_starts(self, monkeypatch):
        # As the owner routes do: a rewrite's check on the event loop sees the change
        # before the delete's file I/O starts.
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        _seed(ADA, BOB)
        _save()
        cfg = KiroCrewConfig.load()
        _seed(BOB)
        real, seen = ws.delete_writing_style, []

        def record_then_delete(*args: Any, **kwargs: Any) -> bool:
            seen.append(ws.writing_style_revision(ADA))
            return real(*args, **kwargs)

        monkeypatch.setattr(ws, "delete_writing_style", record_then_delete)
        report = asyncio.run(_remove_member_leftovers(ADA, cfg, "", None, "test"))
        assert ("removed", "writing style", "") in report
        assert seen == [None]

    def test_a_bot_list_read_with_its_rows_discarded_keeps_the_record(self):
        # A malformed row of a live Bot on the slug is dropped by the load, which then
        # marks only ``agents`` degraded: that read cannot show the slug unclaimed.
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        _seed(ADA)
        _save()
        cfg = KiroCrewConfig.load()
        degraded = KiroCrewConfig(_degraded_sections=frozenset({"agents"}))
        with patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=degraded):
            report = asyncio.run(_remove_member_leftovers(ADA, cfg, "", None, "test"))
        assert not [row for row in report if row[1] == "writing style"]
        assert ws.read_writing_style(ADA, ADA) == STYLE

    def test_a_slug_a_live_bot_still_claims_keeps_its_record(self):
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        _seed(ADA)
        _save()
        report = asyncio.run(_remove_member_leftovers(ADA, KiroCrewConfig.load(), "", None, "t"))
        assert not [r for r in report if r[1] == "writing style"]
        assert ws.read_writing_style(ADA, ADA) == STYLE

    def test_no_backup_component_carries_member_records(self):
        from kiro_crew.member_records import MEMBER_RECORDS_LEAF
        from kiro_crew.snapshot_components import COMPONENTS

        staged = [p for spec in COMPONENTS.values() for p in (*spec.files, *spec.trees)]
        assert staged
        assert not [p for p in staged if p.split("/")[0] == MEMBER_RECORDS_LEAF]


# ── the owner routes ──


def _app() -> web.Application:
    from kiro_crew.dashboard.handlers.members import (
        api_member_writing_style_delete,
        api_member_writing_style_get,
        api_member_writing_style_put,
    )

    @web.middleware
    async def _auth(request: web.Request, handler):
        who = request.headers.get("X-Test-Auth", "owner")
        request["app"] = "some-app" if who == "app" else ""
        request["user"] = {"owner": "local-app", "app": "local-app"}.get(who, who)
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    app["state"] = types.SimpleNamespace(owner_id="", get_slot=lambda _key: None)
    path = "/api/members/{slug}/writing-style"
    app.router.add_get(path, api_member_writing_style_get)
    app.router.add_put(path, api_member_writing_style_put)
    app.router.add_delete(path, api_member_writing_style_delete)
    return app


def _call(method: str, path: str, *, who: str = "owner", **kwargs: Any) -> tuple[int, Any]:
    async def go() -> tuple[int, Any]:
        async with TestClient(TestServer(_app())) as client:
            response = await client.request(method, path, headers={"X-Test-Auth": who}, **kwargs)
            return response.status, await response.json()

    return asyncio.run(go())


@pytest.fixture
def audits(monkeypatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.members._sel",
        lambda: types.SimpleNamespace(log_api_access=lambda **kw: rows.append(kw)),
    )
    return rows


@pytest.fixture
def personal(monkeypatch):
    """A Crew one person uses; the tests that need a shared one patch it back."""
    monkeypatch.setattr(
        "kiro_crew.shared_crew.memory_changes.crew_is_shared_strict", lambda *_a: False
    )


PATH = f"/api/members/{ADA}/writing-style"
BODY = {"member": ADA, "enabled": True, "profile": PROFILE, "examples": [EXAMPLE]}


@pytest.mark.usefixtures("personal")
class TestOwnerRoutes:
    def test_put_then_get_round_trips_and_audits_no_text(self, audits, caplog):
        _seed(ADA)
        with caplog.at_level(logging.DEBUG):
            assert _call("PUT", PATH, json=BODY) == (200, {"slug": ADA, "ok": True})
            status, got = _call("GET", f"{PATH}?member={ADA}")
        assert status == 200
        assert (got["enabled"], got["profile"], got["examples"], got["shared"]) == (
            True,
            PROFILE,
            [EXAMPLE],
            False,
        )
        assert got["limits"]["profile_max_chars"] == ws.PROFILE_MAX_CHARS
        assert audits and all(PROFILE not in json.dumps(row) for row in audits)
        assert "profile_chars=" in audits[0]["resources"]
        assert PROFILE not in caplog.text and EXAMPLE not in caplog.text

    @pytest.mark.parametrize("lost", ["agents", DEGRADED_WHOLE_CONFIG])
    def test_put_refuses_a_degraded_roster_before_writing(self, lost):
        cfg = KiroCrewConfig(
            agents={ADA: KiroCrewAgentConfig(member_id=ADA, kiro_agent="kirocrew")},
            _degraded_sections=frozenset({lost}),
        )
        with (
            patch("kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", return_value=cfg),
            patch("kiro_crew.member_writing_style.write_writing_style") as write,
        ):
            status, got = _call("PUT", PATH, json=BODY)
        assert (status, got["code"]) == (503, "config_unreadable")
        write.assert_not_called()

    @pytest.mark.parametrize("lost", ["agents", DEGRADED_WHOLE_CONFIG])
    def test_put_keeps_the_new_record_when_the_recheck_is_degraded(self, lost):
        _seed_with_id(ADA, ADA)
        admitted = KiroCrewConfig.load()
        degraded = KiroCrewConfig(_degraded_sections=frozenset({lost}))
        real_write = ws.write_writing_style
        wrote = False

        def load():
            return degraded if wrote else admitted

        def write_then_degrade(*args, **kwargs):
            nonlocal wrote
            real_write(*args, **kwargs)
            wrote = True

        with (
            patch("kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", side_effect=load),
            patch("kiro_crew.member_writing_style.write_writing_style", write_then_degrade),
        ):
            assert _call("PUT", PATH, json=BODY) == (200, {"slug": ADA, "ok": True})
        assert ws.read_writing_style(ADA, ADA) == STYLE

    @pytest.mark.parametrize("lost", ["agents", DEGRADED_WHOLE_CONFIG])
    def test_delete_keeps_the_record_when_the_commit_point_read_is_degraded(self, lost):
        _seed_with_id(ADA, ADA)
        _save()
        admitted = KiroCrewConfig.load()
        degraded = KiroCrewConfig(_degraded_sections=frozenset({lost}))
        real_delete, at_commit = ws.delete_writing_style, False

        def delete(*args: Any, **kwargs: Any) -> bool:
            # The request resolved the Bot on a clean read; the read under the lock is not.
            nonlocal at_commit
            at_commit = True
            return real_delete(*args, **kwargs)

        with (
            patch(
                "kiro_crew.dashboard.handlers.members.KiroCrewConfig.load",
                side_effect=lambda: degraded if at_commit else admitted,
            ),
            patch("kiro_crew.member_writing_style.delete_writing_style", delete),
        ):
            status, got = _call("DELETE", f"{PATH}?member={ADA}")
        assert (status, got["code"]) == (503, "config_unreadable")
        assert ws.read_writing_style(ADA, ADA) == STYLE

    def test_put_removes_the_record_when_the_bot_is_removed_during_the_write(self):
        _seed_with_id(ADA, ADA)
        real_write = ws.write_writing_style

        def write_then_remove(*args, **kwargs):
            real_write(*args, **kwargs)
            _seed()

        with patch("kiro_crew.member_writing_style.write_writing_style", write_then_remove):
            status, got = _call("PUT", PATH, json=BODY)
        assert (status, got["code"]) == (404, "member_not_found")
        assert not ws.writing_style_path(ADA).exists()

    def test_put_removes_the_record_when_the_bot_is_recreated_during_the_write(self):
        _seed_with_id(ADA, ADA)
        real_write = ws.write_writing_style

        def write_then_recreate(*args, **kwargs):
            real_write(*args, **kwargs)
            _seed_with_id(ADA, "ada-recreated")

        with patch("kiro_crew.member_writing_style.write_writing_style", write_then_recreate):
            status, got = _call("PUT", PATH, json=BODY)
        assert (status, got["code"]) == (404, "member_not_found")
        assert not ws.writing_style_path(ADA).exists()

    @pytest.mark.parametrize(
        ("fails", "answer"),
        [(False, (404, "member_not_found")), (True, (500, "writing_style_write_failed"))],
        ids=["written", "write-raised"],
    )
    def test_the_roster_read_after_a_write_and_its_removal_hold_the_lock(self, fails, answer):
        # The Bot is removed during the write, so the read after it finds the slug gone. A
        # save for a Bot that takes the slug next must not land before that removal.
        _seed_with_id(ADA, ADA)
        real_write, real_delete = ws.write_writing_style, ws.delete_writing_style
        real_load, free, wrote = KiroCrewConfig.load, [], False

        def write_then_remove(*args: Any, **kwargs: Any) -> None:
            nonlocal wrote
            real_write(*args, **kwargs)
            _seed()
            wrote = True
            if fails:
                raise OSError("disk full")

        def load() -> KiroCrewConfig:
            if wrote:
                free.append(_write_lock_is_free())
            return real_load()

        def delete(*args: Any, **kwargs: Any) -> bool:
            free.append(_write_lock_is_free())
            return real_delete(*args, **kwargs)

        with (
            patch("kiro_crew.member_writing_style.write_writing_style", write_then_remove),
            patch("kiro_crew.member_writing_style.delete_writing_style", delete),
            patch("kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", side_effect=load),
        ):
            status, got = _call("PUT", PATH, json=BODY)
        assert ((status, got["code"]), free) == (answer, [False, False])
        assert not ws.writing_style_path(ADA).exists()

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_a_change_reads_the_record_it_replaces_under_the_lock(self, method):
        # Whether the desk line is refreshed follows the change that committed, so no
        # other save may land between that read and the change.
        _seed_with_id(ADA, ADA)
        _save()
        real_read, free = ws.read_writing_style, []

        def read(*args: Any, **kwargs: Any) -> ws.WritingStyle | None:
            free.append(_write_lock_is_free())
            return real_read(*args, **kwargs)

        with patch("kiro_crew.member_writing_style.read_writing_style", read):
            status = _call(method, f"{PATH}?member={ADA}", json={**BODY, "enabled": False})[0]
        assert (status, free) == (200, [False])

    @pytest.mark.parametrize(
        ("method", "name"), [("PUT", "write_writing_style"), ("DELETE", "delete_writing_style")]
    )
    def test_the_route_marks_the_change_before_its_thread_starts(self, monkeypatch, method, name):
        _seed_with_id(ADA, ADA)
        _save()
        real, seen = getattr(ws, name), []

        def record_then_change(*args: Any, **kwargs: Any) -> Any:
            seen.append(ws.writing_style_revision(ADA))
            return real(*args, **kwargs)

        monkeypatch.setattr(ws, name, record_then_change)
        assert _call(method, f"{PATH}?member={ADA}", json=BODY)[0] == 200
        assert seen == [None]

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_a_change_that_resolved_the_bot_before_a_rename_changes_nothing(self, method):
        _seed_with_id(ADA, ADA)
        _save()
        real_read = ws.read_writing_style

        def rename_then_read(*args: Any, **kwargs: Any) -> ws.WritingStyle | None:
            # Read right before the change: the Bot is renamed after the request resolved it.
            _seed_with_id("ada-renamed", ADA)
            return real_read(*args, **kwargs)

        with patch("kiro_crew.member_writing_style.read_writing_style", rename_then_read):
            status, got = _call(method, f"{PATH}?member={ADA}", json={**BODY, "profile": "x" * 50})
        assert (status, got["code"]) == (409, "member_changed")
        assert ws.read_writing_style(ADA, ADA) == STYLE

    @pytest.mark.parametrize(
        "roster",
        [
            pytest.param({ADA: ADA, "Ada": ""}, id="a-second-bot-on-the-slug"),
            pytest.param({"ada-renamed": ADA}, id="renamed-with-its-id"),
        ],
    )
    def test_put_keeps_the_record_while_a_bot_holds_the_slug_after_the_write(self, roster):
        _seed_with_id(ADA, ADA)
        real_write = ws.write_writing_style

        def write_then_change(*args, **kwargs):
            real_write(*args, **kwargs)
            cfg = KiroCrewConfig()
            cfg.agents = {
                name: KiroCrewAgentConfig(member_id=member_id, kiro_agent="kirocrew")
                for name, member_id in roster.items()
            }
            cfg.save()
            _invalidate_config_cache()

        with patch("kiro_crew.member_writing_style.write_writing_style", write_then_change):
            status, got = _call("PUT", PATH, json=BODY)
        assert (status, got["code"]) == (409, "member_changed")
        assert ws.read_writing_style(ADA, ADA) == STYLE

    def test_no_record_reads_as_off(self):
        _seed(ADA)
        status, got = _call("GET", f"{PATH}?member={ADA}")
        assert status == 200 and (got["enabled"], got["profile"], got["examples"]) == (
            False,
            "",
            [],
        )

    @pytest.mark.parametrize(
        ("body", "code"),
        [
            ({**BODY, "profile": "x" * (ws.PROFILE_MAX_CHARS + 1)}, "profile_too_long"),
            ({**BODY, "examples": [EXAMPLE] * 4}, "too_many_examples"),
            ({**BODY, "examples": ["too short"]}, "example_length"),
            ({**BODY, "member": BOB}, "member_slug_mismatch"),
            ({"enabled": True, "profile": PROFILE}, "missing_member"),
        ],
    )
    def test_a_value_outside_a_cap_is_a_400_and_writes_nothing(self, body, code):
        _seed(ADA, BOB)
        status, got = _call("PUT", PATH, json=body)
        assert (status, got["code"]) == (400, code)
        assert not ws.writing_style_path(ADA).exists()

    @pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
    def test_an_app_token_is_refused_as_on_the_soul_routes(self, method):
        _seed(ADA)
        _save()
        status, got = _call(method, f"{PATH}?member={ADA}", who="app", json=BODY)
        assert (status, got["code"]) == (404, "not_found")
        assert ws.read_writing_style(ADA, ADA) == STYLE

    @pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
    def test_a_shared_crew_teammate_who_passes_the_owner_gate_is_refused(self, method, monkeypatch):
        from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

        _seed(ADA)
        _save()
        monkeypatch.setattr(
            "kiro_crew.shared_crew.teammate_access.is_shared_crew_teammate",
            lambda request: request.get("user") == "teammate",
        )
        with patch(
            "kiro_crew.shared_crew.teammate_access.is_owner_only_for_teammates",
            return_value=False,
        ):
            status, got = _call(method, f"{PATH}?member={ADA}", who="teammate", json=BODY)
            assert is_owner_dashboard_request(_Teammate()) is True
        assert (status, got["code"]) == (403, "machine_owner_only")
        assert ws.read_writing_style(ADA, ADA) == STYLE

    def test_a_non_owner_is_refused_before_any_validation(self):
        refusal = AsyncMock(
            side_effect=lambda *_a: web.json_response({"error": "owner only"}, status=403)
        )
        with patch(
            "kiro_crew.dashboard.handlers.members.require_owner_dashboard_request", new=refusal
        ):
            status, _got = _call("PUT", "/api/members/Not_A_Slug/writing-style", json={})
        assert status == 403

    def test_the_switch_cannot_turn_on_on_a_shared_crew(self, monkeypatch):
        _seed(ADA)
        monkeypatch.setattr(
            "kiro_crew.shared_crew.memory_changes.crew_is_shared_strict", lambda *_a: True
        )
        status, got = _call("PUT", PATH, json=BODY)
        assert (status, got["code"]) == (409, "writing_style_shared")
        assert _call("PUT", PATH, json={**BODY, "enabled": False})[0] == 200
        assert _call("GET", f"{PATH}?member={ADA}")[1]["shared"] is True

    def test_an_unreadable_sharing_mode_keeps_the_switch_off(self, monkeypatch):
        _seed(ADA)

        def unreadable(*_a):
            raise RuntimeError("mode unreadable")

        monkeypatch.setattr(
            "kiro_crew.shared_crew.memory_changes.crew_is_shared_strict", unreadable
        )
        assert _call("PUT", PATH, json=BODY)[1]["code"] == "writing_style_shared"

    def test_a_slug_two_bots_share_is_refused(self):
        cfg = KiroCrewConfig()
        cfg.agents = {
            ADA: KiroCrewAgentConfig(kiro_agent="kirocrew"),
            "Ada": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        }
        with patch("kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", return_value=cfg):
            status, got = _call("PUT", PATH, json=BODY)
        assert (status, got["code"]) == (409, "writing_style_slug_ambiguous")

    def test_delete_removes_the_record(self):
        _seed(ADA)
        _save()
        assert _call("DELETE", f"{PATH}?member={ADA}") == (
            200,
            {"slug": ADA, "ok": True, "removed": True},
        )
        assert not ws.writing_style_path(ADA).exists()

    def test_only_a_change_of_in_use_refreshes_the_bots_desk_line(self, monkeypatch):
        _seed(ADA)
        refreshed: list[str] = []

        async def refresh(_request: Any, slug: str) -> None:
            refreshed.append(slug)

        monkeypatch.setattr("kiro_crew.dashboard.handlers.members._refresh_desk_line", refresh)
        _call("PUT", PATH, json=BODY)
        _call("PUT", PATH, json={**BODY, "profile": PROFILE + " Signs off with Thanks."})
        _call("PUT", PATH, json={**BODY, "enabled": False})
        _call("PUT", PATH, json=BODY)
        _call("DELETE", f"{PATH}?member={ADA}")
        assert refreshed == [ADA, ADA, ADA, ADA]

    @pytest.mark.parametrize(
        ("method", "path", "kwargs", "code"),
        [
            (
                "GET",
                f"/api/members/Not_A_Slug/writing-style?member={ADA}",
                {},
                "invalid_member_slug",
            ),
            ("PUT", "/api/members/Not_A_Slug/writing-style", {"json": BODY}, "invalid_member_slug"),
            (
                "DELETE",
                f"/api/members/Not_A_Slug/writing-style?member={ADA}",
                {},
                "invalid_member_slug",
            ),
            ("GET", PATH, {}, "missing_member"),
            ("DELETE", PATH, {}, "missing_member"),
            ("PUT", PATH, {"data": "not json"}, "invalid_json"),
            ("PUT", PATH, {"json": [BODY]}, "invalid_json"),
        ],
    )
    def test_a_malformed_request_is_a_400_with_its_code(self, method, path, kwargs, code):
        _seed(ADA)
        _save()
        status, got = _call(method, path, **kwargs)
        assert (status, got["code"]) == (400, code)
        assert ws.read_writing_style(ADA, ADA) == STYLE

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_a_bot_the_config_does_not_name_is_404(self, method):
        status, got = _call(method, f"{PATH}?member={ADA}", json=BODY)
        assert (status, got["code"]) == (404, "member_not_found")
        assert not ws.writing_style_path(ADA).exists()

    @pytest.mark.parametrize(
        ("method", "target"), [("PUT", "write_writing_style"), ("DELETE", "delete_writing_style")]
    )
    def test_a_failed_write_is_a_500_and_logs_no_text(self, method, target, caplog):
        _seed(ADA)

        def fail(*_a, **_k):
            raise OSError("disk full")

        with patch(f"kiro_crew.member_writing_style.{target}", side_effect=fail):
            with caplog.at_level(logging.DEBUG):
                status, got = _call(method, f"{PATH}?member={ADA}", json=BODY)
        assert (status, got["code"]) == (500, "writing_style_write_failed")
        assert PROFILE not in caplog.text


def test_get_reads_an_unreadable_identity_allowlist_as_shared():
    from kiro_crew.shared_crew import access

    _seed(ADA)
    _save()
    access.note_tailnet(enabled=False, host="", identity_config_unreadable=True)
    try:
        status, got = _call("GET", f"{PATH}?member={ADA}")
    finally:
        access._reset_setup_paths_for_tests()
    assert status == 200
    assert got["shared"] is True


def test_a_change_of_in_use_flags_the_bots_chat_to_re_inject_its_desk_line(monkeypatch):
    from kiro_crew.dashboard.handlers import members_writing_style as style_routes

    marked: list[tuple[str, int]] = []
    state = types.SimpleNamespace(
        sessions=types.SimpleNamespace(
            mark_needs_reinjection=lambda key: marked.append((key, threading.get_ident()))
        )
    )
    # ``asyncio.run`` runs the loop on this thread: a read, or the flag's session-map
    # write that waits on the map's lock, would block the loop there.
    loop_thread = threading.get_ident()
    read_threads: list[int] = []

    def read_dm_binding(_slug: str) -> dict[str, str]:
        read_threads.append(threading.get_ident())
        return {"memory_store": ADA}

    monkeypatch.setattr("kiro_crew.members.read_dm_binding", read_dm_binding)
    monkeypatch.setattr(
        "kiro_crew.members.member_thread_session_alias",
        lambda slug, _store: f"dashboard:member-{slug}",
    )
    asyncio.run(style_routes._refresh_desk_line(types.SimpleNamespace(app={"state": state}), ADA))
    assert [key for key, _thread in marked] == [f"dashboard:member-{ADA}"]
    assert marked[0][1] != loop_thread
    assert len(read_threads) == 1 and read_threads[0] != loop_thread


def test_a_rewrite_cancelled_while_its_record_is_deleted_still_flags_the_key(monkeypatch):
    # A cancel inside the retired record's delete must not leave the key unflagged, or
    # the next rewrite would prompt into the conversation that holds this draft.
    from kiro_crew import member_writing_style_turn as turn
    from kiro_crew.llm_helpers_parts import background_turns

    client = types.SimpleNamespace(session_id="conv-1")
    sessions = types.SimpleNamespace(get_provider=lambda _key: client)

    async def cancelled(*_args: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(background_turns, "_delete_retired_conversation_record", cancelled)
    monkeypatch.setattr(turn, "_unemptied", {})
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(turn._settle(sessions, client, "conv-1", "_writing_style"))
    assert turn._unemptied == {"_writing_style": (client, "conv-1")}


def test_a_bot_with_no_chat_has_nothing_to_refresh(monkeypatch):
    from kiro_crew.dashboard.handlers import members_writing_style as style_routes

    state = types.SimpleNamespace(sessions=MagicMock())
    monkeypatch.setattr("kiro_crew.members.read_dm_binding", lambda _slug: None)
    asyncio.run(style_routes._refresh_desk_line(types.SimpleNamespace(app={"state": state}), ADA))
    state.sessions.mark_needs_reinjection.assert_not_called()


class _Teammate(dict):  # type: ignore[type-arg]
    """A teammate's request as ``is_owner_dashboard_request`` reads it."""

    def __init__(self) -> None:
        super().__init__(user="teammate", app="")
        self.app = {"state": types.SimpleNamespace(owner_id="")}
