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
import contextlib
import errno
import hashlib
import json
import logging
import os
import threading
import types
import unicodedata
from collections.abc import Iterator
from pathlib import Path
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
    update_config_locked,
)

ADA, BOB = "ada", "bob"
PROFILE = "Short and warm. Opens with Hi and the first name, and puts the ask first."
EXAMPLE = "Hi Sam, can we move the review to Thursday? The draft needs one more pass."
STYLE = ws.WritingStyle(enabled=True, profile=PROFILE, examples=(EXAMPLE,))
#: A record as the writer stores it for ADA, which holds the member ID ADA.
_RECORD = {
    "member": ADA,
    "member_id": ADA,
    "slug": ADA,
    "enabled": True,
    "profile": PROFILE,
    "examples": [EXAMPLE],
}


def _write_roster(agents: dict[str, KiroCrewAgentConfig], **settings: Any) -> None:
    """Make *agents* the Bot list on disk, as a Bot create, delete or key edit leaves it.

    Under the config lock with ``allow_bot_loss``, because a delete of the last Bot, or a
    Bot made again under another stable ID, drops every Bot the file held, which
    ``KiroCrewConfig.save`` refuses. *settings* are top-level fields to set beside it.
    """
    shape = KiroCrewConfig()
    shape.agents = agents
    rows = shape.to_dict()["agents"]

    def mutate(data: dict[str, Any]) -> dict[str, Any]:
        return {**data, **settings, "agents": rows}

    update_config_locked(mutate=mutate, allow_bot_loss=True)
    _invalidate_config_cache()


def _seed(*names: str) -> None:
    _write_roster({name: KiroCrewAgentConfig(kiro_agent="kirocrew") for name in names})


def _seed_with_id(name: str, member_id: str) -> None:
    _write_roster({name: KiroCrewAgentConfig(member_id=member_id, kiro_agent="kirocrew")})


def _save(name: str = ADA, style: ws.WritingStyle = STYLE) -> None:
    # As the owner route saves: under the member ID its config read resolved.
    agent = KiroCrewConfig.load().agents.get(name)
    ws.write_writing_style(
        members_mod.member_slug(name),
        member=name,
        member_id=str(getattr(agent, "member_id", "") or ""),
        style=style,
    )


def _repair_an_unreadable_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Load an unparseable ``config.local.json`` once, then repair it.

    That load leaves the process-wide whole-config marker, which lasts until a restart.
    No endorsed copy is served for the bad read, as on a host that seals no config file.
    """
    from kiro_crew.config import loader, loosening_provenance

    monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)
    overlay = loader.config_local_path()
    overlay.write_text("{not json", encoding="utf-8")
    _invalidate_config_cache()
    assert KiroCrewConfig.load()._overlay_unreadable is True
    overlay.unlink()
    _invalidate_config_cache()
    repaired = KiroCrewConfig.load()
    assert DEGRADED_WHOLE_CONFIG in repaired.degraded_sections
    assert repaired._overlay_unreadable is False


@contextlib.contextmanager
def _unreachable_record(monkeypatch: pytest.MonkeyPatch, slug: str) -> Iterator[None]:
    """*slug*'s record sits in a directory the gateway may not search.

    ``Path.exists()`` is the one Python 3.14 defines, ``os.path.exists``, which reads a
    path it cannot stat as absent.
    """
    record, real_stat = os.fspath(ws.writing_style_path(slug)), os.stat

    def unreachable(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if os.fspath(path) == record:
            raise PermissionError(errno.EACCES, "search permission denied", record)
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "exists", lambda self, **_kw: os.path.exists(self))
        patched.setattr(os, "stat", unreachable)
        yield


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
        with ws.writing_style_observed(ADA):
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
        real = members_mod._persist_member_record
        during: list[int | None] = []

        def persist(*args: Any, **kwargs: Any) -> None:
            during.append(ws.writing_style_revision(ADA))
            real(*args, **kwargs)

        monkeypatch.setattr("kiro_crew.members._persist_member_record", persist)
        with ws.writing_style_observed(ADA):
            before = ws.writing_style_revision(ADA)
            _save() if operation == "save" else ws.delete_writing_style(ADA)
            # While the change is in flight the record has no revision a check can match.
            assert during == [None]
            assert ws.writing_style_revision(ADA) == before + 2

    @pytest.mark.parametrize("operation", ["save", "delete"])
    def test_a_failed_record_write_moves_the_revision(self, monkeypatch, operation):
        _seed(ADA)
        if operation == "delete":
            _save()

        def fail(*_args: Any, **_kwargs: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr("kiro_crew.members._persist_member_record", fail)
        with ws.writing_style_observed(ADA):
            before = ws.writing_style_revision(ADA)
            with pytest.raises(OSError, match="disk full"):
                _save() if operation == "save" else ws.delete_writing_style(ADA)
            assert ws.writing_style_revision(ADA) == before + 2

    @pytest.mark.parametrize("operation", ["save", "delete", "delete-nothing"])
    def test_a_change_that_writes_nothing_moves_no_revision(self, operation):
        # Its guard refused it, or a delete found no record: the record is as it was, so a
        # revision a rewrite captured stays valid.
        _seed(ADA)
        if operation != "delete-nothing":
            _save()

        def refuse() -> None:
            raise RuntimeError("refused before the write")

        with ws.writing_style_observed(ADA):
            before = ws.writing_style_revision(ADA)
            if operation == "delete-nothing":
                assert ws.delete_writing_style(ADA) is False
            else:
                with pytest.raises(RuntimeError, match="refused before the write"):
                    if operation == "save":
                        ws.write_writing_style(
                            ADA, member=ADA, member_id="", style=STYLE, guard=refuse
                        )
                    else:
                        ws.delete_writing_style(ADA, guard=refuse)
            assert ws.writing_style_revision(ADA) == before

    def test_no_revision_is_kept_once_no_change_or_rewrite_holds_it(self):
        # Bots made and deleted one after another, with a style or without one, leave
        # no revision in the gateway.
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        def make_and_delete(name: str, *, save: bool) -> Any:
            _seed(name, BOB)
            if save:
                _save(name)
            cfg = KiroCrewConfig.load()
            _seed(BOB)
            return asyncio.run(_remove_member_leftovers(name, cfg, "", None, "test"))

        assert ("removed", "writing style", "") in make_and_delete("ann", save=True)
        assert ("removed", "writing style", "") in make_and_delete("bea", save=True)
        make_and_delete("cal", save=False)
        assert ws._WRITING_STYLE_REVISIONS == {}
        assert (ws._WRITING_STYLE_CHANGES, ws._WRITING_STYLE_OBSERVERS) == ({}, {})

    def test_a_held_revision_moves_across_a_delete_and_a_new_save(self):
        # A rewrite that holds a revision across a delete and a new record of the same
        # Bot still sees the change; the revision goes once the rewrite lets go.
        _seed(ADA)
        _save()
        with ws.writing_style_observed(ADA):
            captured = ws.writing_style_revision(ADA)
            ws.delete_writing_style(ADA)
            _save()
            assert ws.writing_style_revision(ADA) != captured
        assert ws._WRITING_STYLE_REVISIONS == {}

    def test_the_writer_stores_every_field_the_read_requires_with_its_type(self):
        # The strict read takes a record only in the shape the writer stores.
        _seed(ADA)
        _save()
        stored = json.loads(ws.writing_style_path(ADA).read_text(encoding="utf-8"))
        assert {key: type(value) for key, value in stored.items()} == dict(ws._RECORD_FIELDS)

    def test_the_read_is_name_scoped_across_a_slug_collision(self):
        _seed(ADA)
        ws.write_writing_style(ADA, member="Ada", member_id="", style=STYLE)
        assert ws.read_writing_style(ADA, ADA) is None

    def test_a_record_with_nothing_in_it_is_deleted(self):
        _seed(ADA)
        _save()
        _save(style=ws.WritingStyle(enabled=False, profile="  ", examples=()))
        assert not ws.writing_style_path(ADA).exists()

    def test_a_delete_raises_for_a_record_it_cannot_reach_and_keeps_it(self, monkeypatch):
        _seed(ADA)
        _save()
        saved = ws.writing_style_path(ADA).read_bytes()
        with _unreachable_record(monkeypatch, ADA), pytest.raises(PermissionError):
            ws.delete_writing_style(ADA)
        assert ws.writing_style_path(ADA).read_bytes() == saved

    @pytest.mark.parametrize(
        "body",
        [
            "not json {",
            json.dumps(["a", "list"]),
            json.dumps({"member": ADA, "member_id": ADA, "profile": PROFILE * 40}),
            # Nested past the decoder's recursion limit, well inside the byte cap.
            pytest.param("[" * 30000 + "]" * 30000, id="nested"),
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

    @pytest.mark.parametrize(
        ("saved", "answered"),
        [("NFD", "NFC"), ("NFC", "NFD")],
        ids=["saved-decomposed", "answered-decomposed"],
    )
    def test_an_example_is_an_echo_whatever_its_unicode_form(self, saved, answered):
        # Every 40-character run holds an accent, so only a Unicode fold can match one.
        example = "Salut Hélène, peut-on déplacer la réunion à jeudi ? Le brouillon est à relire."
        style = ws.WritingStyle(
            enabled=True, profile=PROFILE, examples=(unicodedata.normalize(saved, example),)
        )
        answer = unicodedata.normalize(answered, "Bien sûr. " + example)
        assert ws.echoes_owner_text(answer, "Dear Sam, please move the meeting.", style)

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

    @pytest.mark.parametrize("mode", ["shared", "unreadable"])
    def test_the_desk_line_is_left_out_where_the_route_refuses_the_crew_as_shared(
        self, tmp_path, monkeypatch, mode
    ):
        def sharing(*_args: Any, **_kwargs: Any) -> bool:
            if mode == "unreadable":
                raise RuntimeError("the team configuration is unreadable")
            return True

        monkeypatch.setattr("kiro_crew.shared_crew.memory_changes.crew_is_shared_strict", sharing)
        _seed(ADA)
        _save()
        built = _builder(tmp_path).build_session_context(
            session_key="dashboard:member-ada", member=ADA
        )
        assert _desk_line() not in built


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
        # Reported, as the owner's routes cannot show the record once the Bot is gone.
        assert [row for row in report if row[1] == "writing style"] == [
            ("kept", "writing style", "")
        ]
        assert ws.read_writing_style(ADA, ADA) == STYLE

    def test_a_repaired_config_lets_the_bot_delete_remove_the_record(self, monkeypatch):
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        _seed(ADA, BOB)
        _save()
        cfg = KiroCrewConfig.load()
        _seed(BOB)
        _repair_an_unreadable_overlay(monkeypatch)
        report = asyncio.run(_remove_member_leftovers(ADA, cfg, "", None, "test"))
        assert ("removed", "writing style", "") in report
        assert not ws.writing_style_path(ADA).exists()

    def test_a_record_the_bot_delete_cannot_reach_is_a_failed_step_and_stays(self, monkeypatch):
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        _seed(ADA, BOB)
        _save()
        saved = ws.writing_style_path(ADA).read_bytes()
        cfg = KiroCrewConfig.load()
        _seed(BOB)
        with _unreachable_record(monkeypatch, ADA):
            report = asyncio.run(_remove_member_leftovers(ADA, cfg, "", None, "test"))
        assert ("failed", "writing style", "") in report
        assert ws.writing_style_path(ADA).read_bytes() == saved

    def test_a_slug_a_live_bot_still_claims_keeps_its_record(self):
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        _seed(ADA)
        _save()
        report = asyncio.run(_remove_member_leftovers(ADA, KiroCrewConfig.load(), "", None, "t"))
        assert [r for r in report if r[1] == "writing style"] == [("kept", "writing style", "")]
        assert ws.read_writing_style(ADA, ADA) == STYLE

    def test_a_claimed_slug_with_no_record_reports_no_writing_style(self):
        from kiro_crew.dashboard.agent_admin.crew_removal import _remove_member_leftovers

        _seed(ADA)
        report = asyncio.run(_remove_member_leftovers(ADA, KiroCrewConfig.load(), "", None, "t"))
        assert not [r for r in report if r[1] == "writing style"]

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

    from kiro_crew.shared_crew.teammate_gate import teammate_rule_middleware

    # The teammate gate last, innermost, as the dashboard installs it.
    app = web.Application(middlewares=[_auth, teammate_rule_middleware])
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
# From a page that read no record: an empty revision.
BODY = {"member": ADA, "enabled": True, "profile": PROFILE, "examples": [EXAMPLE], "revision": ""}


def _revision(slug: str) -> str:
    """The revision the owner's GET hands out for *slug*'s record, ``""`` with none."""
    try:
        return hashlib.sha256(ws.writing_style_path(slug).read_bytes()).hexdigest()
    except FileNotFoundError:
        return ""


def _change(method: str, **over: Any) -> tuple[int, Any]:
    """A PUT or DELETE from a page that read the record as it is now."""
    revision = _revision(ADA)
    return _call(
        method,
        f"{PATH}?member={ADA}&revision={revision}",
        json={**BODY, "revision": revision, **over},
    )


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

    def test_get_refuses_a_record_it_cannot_read_and_keeps_it(self):
        # A blank form for a record the read could not open would let a save write over it.
        _seed_with_id(ADA, ADA)
        assert _call("PUT", PATH, json=BODY) == (200, {"slug": ADA, "ok": True})
        saved = ws.writing_style_path(ADA).read_bytes()
        locked = PermissionError("the record is locked")
        with patch("kiro_crew.member_writing_style.read_bytes_with_retry", side_effect=locked):
            status, got = _call("GET", f"{PATH}?member={ADA}")
            # The desk line and the rewrite keep reading it as none.
            assert ws.read_writing_style(ADA, ADA) is None
        assert (status, got["code"]) == (503, "writing_style_unreadable")
        assert PROFILE not in json.dumps(got)
        assert ws.writing_style_path(ADA).read_bytes() == saved

    def test_delete_fails_for_a_record_it_cannot_reach_and_keeps_it(self, monkeypatch):
        # Answering ``removed: false`` would tell the owner there was nothing to delete.
        _seed_with_id(ADA, ADA)
        assert _call("PUT", PATH, json=BODY) == (200, {"slug": ADA, "ok": True})
        saved = ws.writing_style_path(ADA).read_bytes()
        with _unreachable_record(monkeypatch, ADA):
            status, got = _change("DELETE")
        assert (status, got["code"]) == (500, "writing_style_write_failed")
        assert ws.writing_style_path(ADA).read_bytes() == saved

    def test_get_refuses_a_record_path_it_cannot_resolve(self):
        _seed_with_id(ADA, ADA)
        refused = members_mod.MemberSlugError("synthetic path refusal")
        with patch("kiro_crew.member_writing_style.writing_style_path", side_effect=refused):
            status, got = _call("GET", f"{PATH}?member={ADA}")
        assert (status, got["code"]) == (503, "writing_style_unreadable")

    @pytest.mark.parametrize(
        "body",
        [
            b"not json {",
            b"\xff\xfe",
            json.dumps(["a", "list"]).encode(),
            json.dumps({"member_id": ADA, "slug": ADA, "profile": PROFILE}).encode(),
            json.dumps({"member": ADA, "member_id": 5, "profile": PROFILE}).encode(),
            json.dumps({"member": ADA, "member_id": "someone-else", "profile": PROFILE}).encode(),
            json.dumps({"member": ADA, "member_id": ADA, "profile": PROFILE * 40}).encode(),
            # A record of the Bot's old name: a false or null ID is not "no ID".
            json.dumps({**_RECORD, "member": "ada-before", "member_id": False}).encode(),
            json.dumps({**_RECORD, "member": "ada-before", "member_id": None}).encode(),
            json.dumps({k: v for k, v in _RECORD.items() if k != "examples"}).encode(),
            json.dumps({**_RECORD, "member": "", "member_id": ""}).encode(),
        ],
        ids=[
            "not-json",
            "not-utf8",
            "not-a-dict",
            "no-member",
            "id-not-text",
            "id-not-slug",
            "cap",
            "id-false",
            "id-null",
            "no-examples",
            "empty-member",
        ],
    )
    def test_get_refuses_a_record_it_cannot_parse_and_keeps_it(self, body):
        _seed_with_id(ADA, ADA)
        path = ws.writing_style_path(ADA)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        status, got = _call("GET", f"{PATH}?member={ADA}")
        assert (status, got["code"]) == (503, "writing_style_unreadable")
        assert path.read_bytes() == body
        assert ws.read_writing_style(ADA, ADA) is None

    @pytest.mark.parametrize(
        "load",
        [
            # A load that discarded the Bot rows, so the Bot is missing from it.
            {"return_value": KiroCrewConfig(_degraded_sections=frozenset({"agents"}))},
            {"side_effect": RuntimeError("synthetic config failure")},
            # The loader keeps a stored ID that is not text as it was written.
            {
                "return_value": KiroCrewConfig(
                    agents={ADA: KiroCrewAgentConfig(member_id=False, kiro_agent="kirocrew")}
                )
            },
        ],
        ids=["bot-rows-unreadable", "load-raises", "bot-id-not-text"],
    )
    def test_get_refuses_when_the_roster_cannot_confirm_the_owner(self, load):
        # One roster load decides a stamped record's owner; a load that cannot read the Bot
        # rows confirms no mismatch, so the record is not shown as absent.
        _seed_with_id(ADA, ADA)
        assert _call("PUT", PATH, json=BODY) == (200, {"slug": ADA, "ok": True})
        saved = ws.writing_style_path(ADA).read_bytes()
        with patch("kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", **load):
            status, got = _call("GET", f"{PATH}?member={ADA}")
            assert ws.read_writing_style(ADA, ADA) is None
        assert (status, got["code"]) == (503, "writing_style_unreadable")
        assert ws.writing_style_path(ADA).read_bytes() == saved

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
            status, got = _change("DELETE")
        assert (status, got["code"]) == (503, "config_unreadable")
        assert ws.read_writing_style(ADA, ADA) == STYLE

    def test_a_save_stamps_the_member_id_the_commit_check_held(self):
        # A roster read that misses the Bot for a moment must not decide the stamp: the
        # record keeps the ID the request resolved and its commit check held, so the
        # Bot still reads its style after a rename.
        _seed_with_id(ADA, ADA)
        with patch("kiro_crew.members._stable_member_slug", return_value=False):
            assert _call("PUT", PATH, json=BODY) == (200, {"slug": ADA, "ok": True})
        record = json.loads(ws.writing_style_path(ADA).read_text(encoding="utf-8"))
        assert record["member_id"] == ADA
        _seed_with_id("ada-renamed", ADA)
        assert ws.read_writing_style(ADA, "ada-renamed") == STYLE

    def test_a_repaired_config_lets_save_and_delete_through(self, monkeypatch):
        _seed_with_id(ADA, ADA)
        _repair_an_unreadable_overlay(monkeypatch)
        assert _call("PUT", PATH, json=BODY) == (200, {"slug": ADA, "ok": True})
        assert _change("DELETE") == (200, {"slug": ADA, "ok": True, "removed": True})
        assert not ws.writing_style_path(ADA).exists()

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
        real_read, free = ws.read_writing_style_with_revision, []

        def read(*args: Any, **kwargs: Any) -> tuple[ws.WritingStyle | None, str]:
            free.append(_write_lock_is_free())
            return real_read(*args, **kwargs)

        with patch("kiro_crew.member_writing_style.read_writing_style_with_revision", read):
            status = _change(method, enabled=False)[0]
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
        assert _change(method)[0] == 200
        assert seen == [None]

    @pytest.mark.parametrize(
        ("method", "name"), [("PUT", "write_writing_style"), ("DELETE", "delete_writing_style")]
    )
    def test_a_change_that_resolved_the_bot_before_a_rename_changes_nothing(self, method, name):
        _seed_with_id(ADA, ADA)
        _save()
        real = getattr(ws, name)

        def rename_then_change(*args: Any, **kwargs: Any) -> Any:
            # Right before the commit check: the Bot is renamed after the request resolved it.
            _seed_with_id("ada-renamed", ADA)
            return real(*args, **kwargs)

        with patch(f"kiro_crew.member_writing_style.{name}", rename_then_change):
            status, got = _change(method, profile="x" * 50)
        assert (status, got["code"]) == (409, "member_changed")
        assert ws.read_writing_style(ADA, ADA) == STYLE

    @pytest.mark.parametrize(
        ("roster", "holder"),
        [
            pytest.param({ADA: ADA, "Ada": ""}, ADA, id="a-second-bot-on-the-slug"),
            pytest.param({"ada-renamed": ADA}, "ada-renamed", id="renamed-with-its-id"),
        ],
    )
    def test_put_keeps_the_record_while_a_bot_holds_the_slug_after_the_write(self, roster, holder):
        _seed_with_id(ADA, ADA)
        real_write = ws.write_writing_style

        def write_then_change(*args, **kwargs):
            real_write(*args, **kwargs)
            _write_roster(
                {
                    name: KiroCrewAgentConfig(member_id=member_id, kiro_agent="kirocrew")
                    for name, member_id in roster.items()
                }
            )

        with patch("kiro_crew.member_writing_style.write_writing_style", write_then_change):
            status, got = _call("PUT", PATH, json=BODY)
        assert (status, got["code"]) == (409, "member_changed")
        # The Bot that holds the record's stable ID reads it.
        assert ws.read_writing_style(ADA, holder) == STYLE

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
            # A rewrite needs a profile, so the switch does not save on without one.
            ({**BODY, "profile": ""}, "profile_required"),
            ({**BODY, "profile": " \n\t "}, "profile_required"),
        ],
    )
    def test_a_value_outside_a_cap_is_a_400_and_writes_nothing(self, body, code):
        _seed(ADA, BOB)
        status, got = _call("PUT", PATH, json=body)
        assert (status, got["code"]) == (400, code)
        assert not ws.writing_style_path(ADA).exists()

    def test_with_the_switch_off_a_record_saves_without_a_profile(self):
        _seed_with_id(ADA, ADA)
        body = {
            "member": ADA,
            "enabled": False,
            "profile": "",
            "examples": [EXAMPLE],
            "revision": "",
        }
        assert _call("PUT", PATH, json=body) == (200, {"slug": ADA, "ok": True})
        assert ws.read_writing_style(ADA, ADA) == ws.WritingStyle(False, "", (EXAMPLE,))

    @pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
    def test_an_app_token_is_refused_as_on_the_soul_routes(self, method):
        _seed(ADA)
        _save()
        status, got = _call(method, f"{PATH}?member={ADA}", who="app", json=BODY)
        assert (status, got["code"]) == (404, "not_found")
        assert ws.read_writing_style(ADA, ADA) == STYLE

    @pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
    def test_a_shared_crew_teammate_who_passes_the_owner_gate_is_refused(self, method, monkeypatch):
        # The teammate passes the owner gate on a route with no row, and these routes'
        # row (members.writing_style in OWNER_RULES) refuses them on every method.
        from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

        _seed(ADA)
        _save()
        monkeypatch.setattr(
            "kiro_crew.shared_crew.teammate_access.is_shared_crew_teammate",
            lambda request: request.get("user") == "teammate",
        )
        status, got = _call(method, f"{PATH}?member={ADA}", who="teammate", json=BODY)
        assert is_owner_dashboard_request(_Teammate()) is True
        assert (status, got["code"]) == (403, "owner_only")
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

    def test_an_enable_refused_on_a_shared_crew_is_audited(self, monkeypatch, audits):
        _seed(ADA)
        monkeypatch.setattr(
            "kiro_crew.shared_crew.memory_changes.crew_is_shared_strict", lambda *_a: True
        )
        status, got = _call("PUT", PATH, json=BODY)
        assert (status, got["code"]) == (409, "writing_style_shared")
        row = audits[-1]
        assert (row["operation"], row["outcome"], row["resources"]) == (
            "members.writing_style.write",
            "denied",
            f"slug={ADA} writing_style_shared",
        )
        assert PROFILE not in str(audits) and EXAMPLE not in str(audits)

    @pytest.mark.parametrize("warm", [True, False], ids=["warm", "cold"])
    def test_a_cold_audit_log_is_written_off_the_event_loop(self, monkeypatch, warm):
        # A warm log only enqueues; a cold one retries its start, with file reads.
        on_loop: list[bool] = []

        def log_api_access(**_kw: Any) -> None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                on_loop.append(False)
            else:
                on_loop.append(True)

        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.members._sel",
            lambda: types.SimpleNamespace(log_api_access=log_api_access),
        )
        monkeypatch.setattr("kiro_crew.sel.sel_is_warm", lambda: warm)
        _seed_with_id(ADA, ADA)
        _save()
        assert _call("GET", f"{PATH}?member={ADA}")[0] == 200
        assert on_loop == [warm]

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

    @pytest.mark.parametrize("saved_as", ["first", ADA], ids=["another-name", "its-old-name"])
    def test_a_legacy_bot_named_like_another_bots_id_reads_no_style(self, saved_as):
        # A legacy Bot named like another Bot's stable ID resolves to that ID's slug. The
        # record there is the other Bot's, even when it was saved under the legacy Bot's
        # name before a rename: that Bot still reads it, and every reader of the legacy
        # Bot's style (this GET, its rewrite and its desk line) gets none.
        _seed_with_id(saved_as, ADA)
        _save(saved_as)
        renamed = KiroCrewConfig()
        renamed.agents = {
            "renamed": KiroCrewAgentConfig(member_id=ADA, kiro_agent="kirocrew"),
            ADA: KiroCrewAgentConfig(kiro_agent="kirocrew"),
        }
        with patch(
            "kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", return_value=renamed
        ):
            assert ws.read_writing_style(ADA, "renamed") == STYLE
            assert ws.read_writing_style(ADA, ADA) is None
            status, got = _call("GET", f"{PATH}?member={ADA}")
        assert status == 200 and (got["profile"], got["examples"]) == ("", [])
        # A save over the other Bot's record names the record it replaces.
        assert got["revision"] == _revision(ADA) != ""

    @pytest.mark.parametrize("copy", ["copy", "bad\x07name"], ids=["copy", "control-character"])
    def test_two_rows_holding_one_member_id_read_no_style(self, copy):
        # A copied row keeps the stable ID of a Bot with a saved style: the record has one
        # owner, so neither row reads it, as neither can save it.
        _seed_with_id(ADA, ADA)
        _save()
        roster = KiroCrewConfig()
        roster.agents = {
            ADA: KiroCrewAgentConfig(member_id=ADA, kiro_agent="kirocrew"),
            copy: KiroCrewAgentConfig(member_id=ADA, kiro_agent="kirocrew"),
        }
        with patch("kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", return_value=roster):
            assert ws.read_writing_style(ADA, ADA) is None
            assert ws.read_writing_style(ADA, copy) is None
            with pytest.raises(ws.WritingStyleUnreadable):
                ws.read_writing_style_strict(ADA, ADA)
            status, got = _call("GET", f"{PATH}?member={ADA}")
        assert (status, got["code"]) == (503, "writing_style_unreadable")
        assert "profile" not in got

    @pytest.mark.parametrize(
        ("other", "dispatchable"),
        [("bad\x07name", False), ("bad\u200bname", False), ("bad name", True)],
        ids=["control-character", "zero-width", "dispatchable"],
    )
    def test_a_save_is_refused_while_any_roster_row_shares_the_slug(self, other, dispatchable):
        # A hand-edited name the roster grammar rejects is still a live Bot: its record
        # must not be replaced from the blank form a legacy Bot on its slug reads.
        assert members_mod.is_dispatchable_member_name(other) is dispatchable
        _seed_with_id(ADA, ADA)
        _save()
        stored = ws.writing_style_path(ADA).read_bytes()
        roster = KiroCrewConfig()
        roster.agents = {
            other: KiroCrewAgentConfig(member_id=ADA, kiro_agent="kirocrew"),
            ADA: KiroCrewAgentConfig(kiro_agent="kirocrew"),
        }
        with patch("kiro_crew.dashboard.handlers.members.KiroCrewConfig.load", return_value=roster):
            revision = _call("GET", f"{PATH}?member={ADA}")[1]["revision"]
            status, got = _call("PUT", PATH, json={**BODY, "revision": revision})
        assert (status, got["code"]) == (409, "writing_style_slug_ambiguous")
        assert ws.writing_style_path(ADA).read_bytes() == stored

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    @pytest.mark.parametrize(
        "other", ["bad\x07name", "bad\u200bname"], ids=["control-character", "zero-width"]
    )
    def test_a_change_after_a_row_the_name_grammar_rejects_takes_the_slug_changes_nothing(
        self, method, other
    ):
        _seed(ADA)
        _save()
        stored = ws.writing_style_path(ADA).read_bytes()
        clean = KiroCrewConfig.load()
        joined = KiroCrewConfig()
        joined.agents = {
            ADA: KiroCrewAgentConfig(kiro_agent="kirocrew"),
            other: KiroCrewAgentConfig(member_id=ADA, kiro_agent="kirocrew"),
        }
        rosters = [clean]
        name = "write_writing_style" if method == "PUT" else "delete_writing_style"
        real = getattr(ws, name)

        def join_then_change(*args: Any, **kwargs: Any) -> Any:
            # Right before the commit check: the row joins the slug after the request resolved it.
            rosters.append(joined)
            return real(*args, **kwargs)

        with (
            patch(
                "kiro_crew.dashboard.handlers.members.KiroCrewConfig.load",
                side_effect=lambda *_a, **_k: rosters[-1],
            ),
            patch(f"kiro_crew.member_writing_style.{name}", join_then_change),
        ):
            status, got = _change(method, profile="x" * 50)
        assert (status, got["code"]) == (409, "member_changed")
        assert ws.writing_style_path(ADA).read_bytes() == stored

    def test_delete_removes_the_record(self):
        _seed(ADA)
        _save()
        assert _change("DELETE") == (200, {"slug": ADA, "ok": True, "removed": True})
        assert not ws.writing_style_path(ADA).exists()

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_a_stale_revision_is_refused_and_keeps_the_newer_record(self, method, audits):
        # Tab A read the record, then tab B saved a newer profile. Tab A's change names the
        # record tab B replaced, so it changes nothing. The refusal names the record now
        # stored, which a change made after the owner sees the refusal sends back.
        _seed_with_id(ADA, ADA)
        _save()
        tab_a = _call("GET", f"{PATH}?member={ADA}")[1]["revision"]
        newer = {**BODY, "profile": PROFILE + " Signs off with Thanks.", "revision": tab_a}
        assert _call("PUT", PATH, json=newer) == (200, {"slug": ADA, "ok": True})
        saved = ws.writing_style_path(ADA).read_bytes()
        stale = {**BODY, "examples": [], "revision": tab_a}
        status, got = _call(method, f"{PATH}?member={ADA}&revision={tab_a}", json=stale)
        assert (status, got["code"]) == (409, "stale_revision")
        assert got["revision"] == hashlib.sha256(saved).hexdigest() != tab_a
        assert ws.writing_style_path(ADA).read_bytes() == saved
        assert "stale_revision" in audits[-1]["resources"]
        current = got["revision"]
        retry = {**stale, "revision": current}
        assert _call(method, f"{PATH}?member={ADA}&revision={current}", json=retry)[0] == 200

    def test_get_hands_out_the_revision_of_the_stored_bytes(self):
        _seed_with_id(ADA, ADA)
        assert _call("GET", f"{PATH}?member={ADA}")[1]["revision"] == ""
        _save()
        stored = hashlib.sha256(ws.writing_style_path(ADA).read_bytes()).hexdigest()
        assert _call("GET", f"{PATH}?member={ADA}")[1]["revision"] == stored

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    def test_a_record_the_commit_check_cannot_read_is_kept(self, method):
        # A record the check under the lock cannot read is not "no record": a page that
        # read none must not replace or remove it.
        _seed_with_id(ADA, ADA)
        _save()
        saved = ws.writing_style_path(ADA).read_bytes()
        locked = PermissionError("the record is locked")
        with patch("kiro_crew.member_writing_style.read_bytes_with_retry", side_effect=locked):
            status, got = _call(method, f"{PATH}?member={ADA}&revision=", json=BODY)
        assert (status, got["code"]) == (503, "writing_style_unreadable")
        assert ws.writing_style_path(ADA).read_bytes() == saved

    @pytest.mark.parametrize("method", ["PUT", "DELETE"])
    @pytest.mark.parametrize(
        "damaged",
        [
            b"not json {",
            json.dumps({**_RECORD, "profile": PROFILE * 40}).encode(),
            b"[" * 30000 + b"]" * 30000,
        ],
        ids=["not-json", "cap", "nested"],
    )
    def test_a_record_the_get_refuses_is_never_replaced_or_removed(self, method, damaged, audits):
        # The record was damaged after the page read it. The change answers as the GET does,
        # so no refusal names a revision for those bytes, and a change that names them
        # anyway changes nothing either.
        _seed_with_id(ADA, ADA)
        _save()
        page = _call("GET", f"{PATH}?member={ADA}")[1]["revision"]
        ws.writing_style_path(ADA).write_bytes(damaged)
        status, got = _call("GET", f"{PATH}?member={ADA}")
        assert (status, got["code"], "revision" in got) == (503, "writing_style_unreadable", False)
        for revision in (page, hashlib.sha256(damaged).hexdigest()):
            body = {**BODY, "revision": revision}
            status, got = _call(method, f"{PATH}?member={ADA}&revision={revision}", json=body)
            assert (status, got["code"], "revision" in got) == (
                503,
                "writing_style_unreadable",
                False,
            )
            assert "writing_style_unreadable" in audits[-1]["resources"]
        assert ws.writing_style_path(ADA).read_bytes() == damaged

    def test_a_record_padded_past_the_size_cap_is_unreadable_and_kept(self, audits):
        # A whole record padded with spaces still parses within the first 64 KiB, so a read
        # cut at the cap would hand out a revision for bytes it never saw. The GET, and
        # the check of every PUT and DELETE, refuse the file, and it stays as it was.
        _seed_with_id(ADA, ADA)
        _save()
        page = _call("GET", f"{PATH}?member={ADA}")[1]["revision"]
        record = ws.writing_style_path(ADA).read_bytes()
        cap = ws._RECORD_MAX_BYTES
        padded = record + b" " * (cap + 1 - len(record))
        assert json.loads(padded[:cap]) == json.loads(record)
        ws.writing_style_path(ADA).write_bytes(padded)
        status, got = _call("GET", f"{PATH}?member={ADA}")
        assert (status, got["code"], "revision" in got) == (503, "writing_style_unreadable", False)
        cut, whole = hashlib.sha256(padded[:cap]).hexdigest(), hashlib.sha256(padded).hexdigest()
        for method in ("PUT", "DELETE"):
            for revision in (page, cut, whole):
                body = {**BODY, "revision": revision}
                status, got = _call(method, f"{PATH}?member={ADA}&revision={revision}", json=body)
                assert (status, got["code"], "revision" in got) == (
                    503,
                    "writing_style_unreadable",
                    False,
                )
                assert "writing_style_unreadable" in audits[-1]["resources"]
        assert ws.writing_style_path(ADA).read_bytes() == padded

    def test_only_a_change_of_in_use_refreshes_the_bots_desk_line(self, monkeypatch):
        _seed(ADA)
        refreshed: list[str] = []

        async def refresh(_request: Any, slug: str) -> None:
            refreshed.append(slug)

        monkeypatch.setattr("kiro_crew.dashboard.handlers.members._refresh_desk_line", refresh)
        _change("PUT")
        _change("PUT", profile=PROFILE + " Signs off with Thanks.")
        _change("PUT", enabled=False)
        _change("PUT")
        _change("DELETE")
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
            (
                "PUT",
                PATH,
                {"json": {key: value for key, value in BODY.items() if key != "revision"}},
                "revision_required",
            ),
            ("PUT", PATH, {"json": {**BODY, "revision": None}}, "revision_required"),
            ("DELETE", f"{PATH}?member={ADA}", {}, "revision_required"),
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
                status, got = _change(method)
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
