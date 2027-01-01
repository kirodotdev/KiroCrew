"""Tests for the ``kiro_agent`` template contract on POST /api/agents.

Dispatch flattens a crew alias to its ``kiro_agent`` pointer
(``config.loader.resolve_agent_bindings``), so a crew whose ``kiro_agent`` is
allowed to default to ``"kirocrew"`` is offered in the chat picker and then
answered by the DEFAULT agent — the picker appears to revert to default, with
only a log line marking the substitution.

The contract these tests pin:

* an omitted, blank or null ``kiro_agent`` is REFUSED (400) — the caller must be
  explicit, so the silent alias-to-default state is unreachable;
* the name must satisfy the shared agent-name grammar, checked before it is used
  to look anything up;
* existence is resolved through ``list_agents()`` — the hardened spec reader —
  never a raw filesystem probe;
* ``"kirocrew"`` stays a perfectly legal explicit CHOICE, because a crew that
  boots the built-in agent against its own workspace/memory store is the common
  case and must keep working;
* any template other than ``"kirocrew"`` or the crew's own key is REFUSED
  (400 ``mate_template_unsupported``): the crewmate's own file is the
  source-free worker and reads no template, so the template's tools and
  restrictions would never reach it;
* a ``"kirocrew"`` missing from the listing is accepted with a WARNING rather
  than refused, matching the sync path's EXECUTABLE INVARIANT posture — an
  edition may resolve a row this listing cannot see.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.config.sections import MemoryConfig, WorkspaceConfig


@pytest.fixture(autouse=True)
def _owner_caller(monkeypatch):
    """Run as the dashboard owner: these tests exercise handler behavior PAST
    the owner boundary on the agents module's mutating endpoints, which has
    its own enumerate-the-invariant coverage in
    test_agents_endpoints_owner_auth.py."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    pass  # Member routing does not depend on OS isolation.


def _fake_config():
    """A stand-in KiroCrewConfig snapshot.

    The handler persists via a delta mutate through ``update_config_locked`` --
    ``_post`` patches that and records the mutated document into
    ``written`` -- so ``saved``/``written`` observe whether and what the
    endpoint persisted.
    """
    saved: list[bool] = []
    return SimpleNamespace(
        agent=SimpleNamespace(provider="acp"),
        memory=MemoryConfig(),
        degraded_sections=frozenset(),
        agents={},
        memory_stores={},
        workspaces={},
        default_workspace="default",
        default_agent="kirocrew",
        save=lambda: saved.append(True),
        saved=saved,
        written={},
    )


def _make_app() -> web.Application:
    from kiro_crew.dashboard.handlers.agents import api_kirocrew_agents_create

    app = web.Application()
    app.router.add_post("/api/agents", api_kirocrew_agents_create)
    return app


async def _post(body, cfg, installed=(), spy=None):
    """POST *body* with the installed-agent listing stubbed to *installed*.

    ``list_agents`` is patched rather than the agents directory: the handler
    resolves existence through it precisely so the read goes via the hardened
    spec reader, and stubbing it keeps the test off the real data home. Pass
    *spy* to observe whether the listing was consulted at all.
    """
    rows = [SimpleNamespace(name=n) for n in installed]

    def _list_agents(*args, **kwargs):
        if spy is not None:
            spy.append(True)
        return rows

    def _fake_update_config_locked(*args, **kwargs):
        doc: dict = {"agents": {}}
        result = kwargs["mutate"](doc)
        cfg.written["doc"] = result
        cfg.saved.append(True)
        return result

    with (
        patch(
            "kiro_crew.dashboard.handlers.agents.KiroCrewConfig.load",
            return_value=cfg,
        ),
        patch(
            "kiro_crew.config.loader.update_config_locked",
            new=_fake_update_config_locked,
        ),
        patch(
            "kiro_crew.dashboard.handlers.agents.list_agents",
            new=_list_agents,
        ),
        patch(
            "kiro_crew.dashboard.handlers.agents._sel",
            return_value=SimpleNamespace(
                log_api_access=lambda **kwargs: None,
            ),
        ),
    ):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/agents", json=body)
            return resp.status, await resp.json()


class TestTemplateMustBeExplicit:
    @pytest.mark.asyncio
    async def test_omitted_template_is_refused(self):
        cfg = _fake_config()
        status, data = await _post({"name": "researcher"}, cfg)
        assert status == 400
        assert "kiro_agent" in data["error"]
        # The machine-readable code is the contract; `error` is advisory prose the
        # dashboard cannot localize (test_error_code_contract enforces this).
        assert data["code"] == "kiro_agent_required"
        # The crew must NOT exist: a 400 that still wrote the alias would leave
        # exactly the broken row the refusal exists to prevent.
        assert cfg.agents == {}
        assert cfg.saved == []

    @pytest.mark.asyncio
    async def test_blank_template_is_refused(self):
        cfg = _fake_config()
        status, data = await _post({"name": "researcher", "kiro_agent": "   "}, cfg)
        assert status == 400
        assert data["code"] == "kiro_agent_required"
        assert cfg.agents == {}

    @pytest.mark.asyncio
    async def test_null_template_is_refused(self):
        """``{"kiro_agent": null}`` must not slip past a `.get(...)` default."""
        cfg = _fake_config()
        status, data = await _post({"name": "researcher", "kiro_agent": None}, cfg)
        assert status == 400
        assert data["code"] == "kiro_agent_required"
        assert cfg.agents == {}


class TestTemplateNameGrammar:
    """The template name must satisfy the shared agent-name grammar.

    A name carrying path separators, traversal or wildcards cannot identify an
    agent, and storing it would leave the crew pointing at nothing. Refusing it
    here also keeps such a value away from every downstream lookup.
    """

    @pytest.mark.parametrize(
        "bad",
        [
            "**",
            "*",
            "?",
            "[a-z]",
            "a/b",  # separator: would escape the agents dir
            "../etc",
            "-leading-hyphen",
            "trailing-hyphen-",
            "with space",
            "x" * 65,  # over the 64-char grammar ceiling
        ],
    )
    @pytest.mark.asyncio
    async def test_invalid_template_name_is_refused(self, bad):
        cfg = _fake_config()
        status, data = await _post({"name": "researcher", "kiro_agent": bad}, cfg)
        assert status == 400, f"{bad!r} produced {status}, not a refusal"
        assert data["code"] == "invalid_kiro_agent_name"
        assert cfg.agents == {}

    @pytest.mark.asyncio
    async def test_invalid_name_never_reaches_the_agent_listing(self):
        """Ordering matters: the grammar gate runs BEFORE the lookup.

        The lookup walks the agent directories, so a name that cannot name an
        agent should be rejected without touching it. This pins the ordering
        rather than only the status code, which a later edit could otherwise
        reverse while keeping every other test in this file green.
        """
        cfg = _fake_config()
        spy: list[bool] = []
        status, _ = await _post({"name": "researcher", "kiro_agent": "../etc"}, cfg, spy=spy)
        assert status == 400
        assert spy == [], "the agent listing was consulted for an invalid name"

    @pytest.mark.asyncio
    async def test_underscores_and_digits_remain_valid(self):
        """The guard must not narrow the legitimate name space.

        The name passes the grammar and reaches the start-template rule, which is
        what answers it.
        """
        cfg = _fake_config()
        status, data = await _post(
            {"name": "crew-d", "kiro_agent": "my_agent2"}, cfg, installed=("my_agent2",)
        )
        assert (status, data["code"]) == (400, "mate_template_unsupported")


class TestExplicitTemplateStillWorks:
    @pytest.mark.asyncio
    async def test_builtin_kirocrew_is_a_legal_choice(self):
        """Only the silent DEFAULT is refused — the value itself is legitimate."""
        cfg = _fake_config()
        status, data = await _post(
            {"name": "researcher", "kiro_agent": "kirocrew", "workspace": "research"},
            cfg,
            installed=("kirocrew",),
        )
        assert status == 200
        assert data["ok"] is True
        # Published already bound to its own file, never to the template.
        assert cfg.written["doc"]["agents"]["researcher"]["kiro_agent"] == "researcher"
        assert cfg.written["doc"]["agents"]["researcher"]["workspace"] == "research"
        # Naming a workspace is a reuse: stored as given, no entry of its own.
        assert "workspaces" not in cfg.written["doc"]

    @pytest.mark.asyncio
    async def test_a_template_of_the_crews_own_name_is_refused(self):
        """Its own file is resolved under its name, so the copy would be skipped."""
        cfg = _fake_config()
        status, data = await _post(
            {"name": "release-bot", "kiro_agent": "release-bot"},
            cfg,
            installed=("kirocrew", "release-bot"),
        )
        assert (status, data["code"]) == (409, "template_name_in_use")
        assert cfg.saved == []

    @pytest.mark.asyncio
    async def test_a_user_level_agent_of_the_crews_name_is_refused(self, monkeypatch):
        """The crewmate would be bound to that agent, which wins over its own copy."""
        monkeypatch.setattr(
            "kiro_crew.mate_config.user_agent_named", lambda name: name == "release-bot"
        )
        cfg = _fake_config()
        status, data = await _post(
            {"name": "release-bot", "kiro_agent": "kirocrew"},
            cfg,
            installed=("kirocrew", "release-bot"),
        )
        assert (status, data["code"]) == (409, "template_name_in_use")
        assert cfg.saved == []

    @pytest.mark.asyncio
    async def test_an_own_file_that_cannot_be_written_refuses_the_create(self, monkeypatch):
        """No Bot is published bound to its template, so none runs the template's grants."""
        from kiro_crew.mate_config import MateConfigError

        def _refuse(name, **_kw):
            raise MateConfigError(f"could not write Bot config for {name!r}")

        monkeypatch.setattr("kiro_crew.mate_config.write_mate_config", _refuse)
        cfg = _fake_config()
        status, data = await _post(
            {"name": "release-bot", "kiro_agent": "kirocrew"}, cfg, installed=("kirocrew",)
        )
        assert (status, data.get("code")) == (409, "bot_config_unwritable")
        assert cfg.saved == []

    @pytest.mark.asyncio
    async def test_a_name_clash_that_appears_after_the_first_check_refuses_the_create(
        self, monkeypatch
    ):
        """A user-level agent of the Bot's name would win over its own file, so the
        create is refused, never published on its template or on that agent."""
        calls: list[str] = []

        def _named(name):
            calls.append(name)
            return len(calls) > 1  # absent at the first check, there at the write

        written: list[str] = []
        monkeypatch.setattr("kiro_crew.mate_config.user_agent_named", _named)
        monkeypatch.setattr(
            "kiro_crew.mate_config.write_mate_config", lambda name, **_kw: written.append(name)
        )
        cfg = _fake_config()
        status, data = await _post(
            {"name": "release-bot", "kiro_agent": "kirocrew"}, cfg, installed=("kirocrew",)
        )
        assert (status, data.get("code")) == (409, "template_name_in_use")
        assert len(calls) == 2 and written == [] and cfg.saved == []

    @pytest.mark.asyncio
    async def test_a_bot_published_after_the_first_check_keeps_its_file(
        self, monkeypatch, tmp_path
    ):
        """Another create of the name publishes first and the owner edits its file:
        this create answers 409 agent_exists and leaves that file as it is."""
        from kiro_crew.config import loader as config_loader
        from kiro_crew.config import paths as paths_mod

        mates = tmp_path / "kiro" / "mates" / "agents"
        mates.mkdir(parents=True)
        monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mates)
        edited = '{"name": "release-bot", "prompt": "the owner\'s edit"}'
        (mates / "release-bot.json").write_text(edited)
        config = tmp_path / "config.json"
        config.write_text('{"agents": {"release-bot": {"kiro_agent": "release-bot"}}}')
        monkeypatch.setattr(config_loader, "config_path", lambda: config)
        cfg = _fake_config()
        status, data = await _post(
            {"name": "release-bot", "kiro_agent": "kirocrew"}, cfg, installed=("kirocrew",)
        )
        assert (status, data.get("code")) == (409, "agent_exists")
        assert (mates / "release-bot.json").read_text() == edited and cfg.saved == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("step", "seed"),
        [
            (step, seed)
            for step in ("file", "owners", "publish", "provision", "cancel")
            for seed in ("none", "file_and_owner", "file_only")
            # The owner entry is written only when it is missing: with it seeded,
            # that write never runs and there is nothing to fail.
            if (step, seed) != ("owners", "file_and_owner")
        ],
    )
    async def test_a_create_that_fails_at_any_step_leaves_the_bot_file_as_it_was(
        self, step, seed, monkeypatch, tmp_path
    ):
        """Whichever step fails after the name check, the Bot's file, its owner
        entry and its snapshot entry end exactly as they were: absent, or a deleted
        Bot's customised file (deleting keeps it) with or without its owner entry."""
        import asyncio
        import json
        import sys
        import threading

        from kiro_crew import mate_config
        from kiro_crew.config import loader as config_loader
        from kiro_crew.config import loader_snapshots
        from kiro_crew.config import paths as paths_mod
        from kiro_crew.member_workspace import MemberWorkspaceUnavailable
        from kiro_crew.testing.wait import async_wait_until

        mates = tmp_path / "kiro" / "mates" / "agents"
        mates.mkdir(parents=True)
        monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mates)
        config = tmp_path / "config.json"
        config.write_text('{"agents": {}}')
        monkeypatch.setattr(config_loader, "config_path", lambda: config)
        bot, owners = mates / "release-bot.json", mates.parent / "owners.json"
        if seed != "none":
            bot.write_bytes(b'{"name": "release-bot", "prompt": "the owner\'s prompt"}')
            config_loader.publish_mate_agents(["release-bot"])
        if seed == "file_and_owner":
            owners.write_text(json.dumps({"release-bot": mate_config._this_home()}))

        def _state():
            entries = json.loads(owners.read_text()) if owners.exists() else {}
            return (
                bot.read_bytes() if bot.exists() else None,
                entries.get("release-bot"),
                "release-bot" in loader_snapshots._MATERIALIZED_MATE_ONLY,
            )

        before, fired = _state(), []
        real_atomic_write, real_publish = (
            mate_config.atomic_write,
            config_loader.publish_mate_agents,
        )

        def _failing_write(path, *args, **kwargs):
            target = bot if step == "file" else owners
            if Path(path) == target and not fired:
                fired.append(step)
                raise OSError("disk full")
            return real_atomic_write(path, *args, **kwargs)

        def _failing_publish(names):
            if not fired:
                fired.append(step)
                raise OSError("snapshot unavailable")
            return real_publish(names)

        def _refuse(cfg, name):
            fired.append(step)
            raise MemberWorkspaceUnavailable("workspace_unavailable", "no directory")

        started, release = threading.Event(), threading.Event()
        real_write = mate_config.write_mate_config

        def _slow_write(name, **kw):
            started.set()
            assert release.wait(10), "the test never released the write"
            fired.append(real_write(name, **kw))

        if step in ("file", "owners"):
            monkeypatch.setattr(mate_config, "atomic_write", _failing_write)
        elif step == "publish":
            monkeypatch.setattr(config_loader, "publish_mate_agents", _failing_publish)
        elif step == "provision":
            monkeypatch.setattr(
                "kiro_crew.dashboard.handlers.agents.provision_member_workspace", _refuse
            )
        else:
            monkeypatch.setattr(mate_config, "write_mate_config", _slow_write)
        handlers: list[asyncio.Task] = []
        real_make_app = _make_app

        def _app_recording_the_handler():
            @web.middleware
            async def _record(request, handler):
                handlers.append(asyncio.current_task())
                return await handler(request)

            app = real_make_app()
            app.middlewares.append(_record)
            return app

        monkeypatch.setattr(sys.modules[__name__], "_make_app", _app_recording_the_handler)
        post = asyncio.ensure_future(
            _post({"name": "release-bot", "kiro_agent": "kirocrew"}, _fake_config(), ("kirocrew",))
        )
        if step == "cancel":
            await async_wait_until(started.is_set)
            handlers[0].cancel()
            release.set()
            with pytest.raises(BaseException):
                await post
            await async_wait_until(handlers[0].done)
            assert handlers[0].cancelled()
        else:
            status, _ = await post
            assert status >= 400
        assert fired  # the injected failure ran
        assert _state() == before

    @pytest.mark.asyncio
    async def test_listed_template_creates_without_warning(self, caplog):
        cfg = _fake_config()
        with caplog.at_level(logging.WARNING):
            status, _ = await _post(
                {"name": "crew-a", "kiro_agent": "kirocrew"},
                cfg,
                installed=("kirocrew", "reviewer"),
            )
        assert status == 200
        assert "not in the installed agent listing" not in caplog.text


class TestMissingTemplateWarnsButCreates:
    @pytest.mark.asyncio
    async def test_unknown_template_warns_and_still_creates(self, caplog):
        cfg = _fake_config()
        with caplog.at_level(logging.WARNING):
            status, _ = await _post({"name": "crew-c", "kiro_agent": "kirocrew"}, cfg, installed=())
        # Accepted (an edition may resolve it even when unlisted)…
        assert status == 200
        assert cfg.written["doc"]["agents"]["crew-c"]["kiro_agent"] == "crew-c"
        # …but the substitution risk is on the record rather than silent.
        assert "not in the installed agent listing" in caplog.text
        assert "'kirocrew'" in caplog.text


class TestStartTemplateIsTheWorker:
    """A crewmate starts as the built-in worker; another template is refused.

    ``mate_config.adopt_own_file`` writes the source-free worker file, so a
    template's ``excludedTools``, ``disabledTools`` and deny rules would be
    dropped without a trace. The refusal lands before anything is written.
    """

    @pytest.mark.asyncio
    async def test_another_template_is_refused_and_nothing_is_written(self):
        cfg = _fake_config()
        status, data = await _post(
            {"name": "crew-e", "kiro_agent": "locked-down"},
            cfg,
            installed=("kirocrew", "locked-down"),
        )
        assert (status, data["code"]) == (400, "mate_template_unsupported")
        assert "built-in worker" in data["error"]
        assert cfg.agents == {}
        assert cfg.saved == []
        assert cfg.written == {}

    @pytest.mark.asyncio
    async def test_the_key_is_what_the_template_is_judged_against(self):
        """A free-form name keys an id; the template is compared with that id.

        "Release Bot" keys ``release-bot``, so naming that template is the
        crew's own key: the start-template rule lets it through to the
        same-name rule, which answers it.
        """
        cfg = _fake_config()
        status, data = await _post(
            {"name": "Release Bot", "kiro_agent": "release-bot"},
            cfg,
            installed=("kirocrew", "release-bot"),
        )
        assert (status, data["code"]) == (409, "template_name_in_use")
        assert cfg.saved == []

    @pytest.mark.asyncio
    async def test_a_template_named_after_the_crew_is_not_this_refusal(self):
        """The Templates tab's Enroll sends ``{name: X, kiro_agent: X}``.

        The start-template rule admits it; the same-name rule answers it.
        """
        cfg = _fake_config()
        status, data = await _post(
            {"name": "reviewer", "kiro_agent": "reviewer"},
            cfg,
            installed=("kirocrew", "reviewer"),
        )
        assert data["code"] != "mate_template_unsupported"
        assert (status, data["code"]) == (409, "template_name_in_use")


def test_start_template_refusal_admits_the_worker_and_the_crews_own_key():
    from kiro_crew.mate_config import MATE_TEMPLATE_UNSUPPORTED, start_template_refusal

    assert start_template_refusal("kirocrew", "crew-e") == ""
    assert start_template_refusal("crew-e", "crew-e") == ""
    assert start_template_refusal("locked-down", "crew-e") == MATE_TEMPLATE_UNSUPPORTED


class TestFirstGreetingOwed:
    """``first_greeting`` on the create records the crewmate's opening question.

    The record is what lets ``POST /api/members/{slug}/greet`` start a
    crewmate's first turn at all (``mate_welcome.NOT_OWED`` otherwise), so a
    create without the flag must never write it.
    """

    @pytest.mark.asyncio
    async def test_flagged_create_marks_a_goal_welcome_owed_under_its_member_id(self):
        from kiro_crew.members import WELCOME_KIND_GOAL, member_slug

        cfg = _fake_config()
        marked: list[tuple[str, str, str]] = []

        def record(name, *, config=None, kind=""):
            marked.append((name, kind, member_slug(name, config)))
            return True

        with patch("kiro_crew.members.mark_welcome_owed", new=record):
            status, data = await _post(
                {"name": "scout", "kiro_agent": "kirocrew", "first_greeting": True},
                cfg,
                installed=("kirocrew",),
            )
        assert status == 200
        assert data["member_id"]
        assert marked == [("scout", WELCOME_KIND_GOAL, data["member_id"])]

    @pytest.mark.asyncio
    async def test_a_crewmate_named_after_a_windows_device_owes_its_welcome_elsewhere(self):
        """``members/nul`` is the NUL device on Windows, so the welcome record a
        crewmate named ``Nul`` owes must land in a directory of another name."""
        from kiro_crew.members import WELCOME_OWED_FILENAME, members_root

        status, data = await _post(
            {"name": "Nul", "kiro_agent": "kirocrew", "first_greeting": True},
            _fake_config(),
            installed=("kirocrew",),
        )

        assert status == 200
        assert re.fullmatch(r"nul-[0-9a-f]{12}", data["member_id"])
        assert (members_root() / data["member_id"] / WELCOME_OWED_FILENAME).is_file()
        assert "nul" not in {entry.name for entry in members_root().iterdir()}

    @pytest.mark.asyncio
    async def test_a_crewmate_named_after_a_windows_device_writes_its_file_under_another_name(
        self,
    ):
        """``mates/agents/Nul.json`` is the NUL device on Windows, so the Bot's own
        file, written before the create publishes, takes the name ``_Nul.json``."""
        import json

        from kiro_crew.config.paths import mate_agents_dir
        from kiro_crew.mate_config import has_mate_config, mate_config_path

        status, _data = await _post(
            {"name": "Nul", "kiro_agent": "kirocrew"}, _fake_config(), installed=("kirocrew",)
        )

        assert status == 200
        assert mate_config_path("Nul") == mate_agents_dir() / "_Nul.json"
        assert json.loads(mate_config_path("Nul").read_text(encoding="utf-8"))["name"] == "Nul"
        assert has_mate_config("Nul")

    @pytest.mark.asyncio
    async def test_a_new_bot_owes_its_heartbeat_default_under_its_member_id(self):
        """Its first goal turns its Heartbeat on (``member_goals.set_goal``)."""
        from kiro_crew import member_goals

        status, data = await _post(
            {"name": "scout", "kiro_agent": "kirocrew"}, _fake_config(), installed=("kirocrew",)
        )
        assert status == 200
        rec = member_goals.read_goals(data["member_id"], "scout")
        assert rec["heartbeat_default"] == member_goals.HEARTBEAT_DEFAULT_OWED
        assert rec["schedules"][member_goals.CADENCE_HEARTBEAT] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("flag", [None, False, "true", 1])
    async def test_a_create_without_the_flag_owes_nothing(self, flag):
        cfg = _fake_config()
        marked: list[str] = []
        body = {"name": "scout", "kiro_agent": "kirocrew"}
        if flag is not None:
            body["first_greeting"] = flag

        def record(name, *, config=None, kind=""):
            marked.append(name)
            return True

        with patch("kiro_crew.members.mark_welcome_owed", new=record):
            status, _ = await _post(body, cfg, installed=("kirocrew",))
        assert status == 200
        assert marked == []


class TestCreateRequestHandle:
    """``request_id`` is the reconcile path for a create whose answer was lost.

    A repeat of the same request is answered with the member that request
    created; any other repeat of a taken name is still ``409 agent_exists``.
    """

    RID = "6f1c2b9e-3d4a-4e5f-8a7b-0c1d2e3f4a5b"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "named",
        [
            {"name": "scout"},
            {"name": "Scout Bot"},
            # Shows the KEY of another crew, which shows a label of its own.
            {"name": "Foo Bar", "display_name": "ranger"},
        ],
    )
    async def test_a_repeat_of_the_same_request_gets_the_member_it_created(self, named):
        cfg = _fake_config()
        other = {"name": "ranger", "display_name": "Range Finder", "kiro_agent": "kirocrew"}
        assert (await _post(other, cfg, installed=("kirocrew",)))[0] == 200
        body = {**named, "kiro_agent": "kirocrew", "request_id": self.RID}
        first = await _post(body, cfg, installed=("kirocrew",))
        again = await _post(body, cfg, installed=("kirocrew",))
        assert first[0] == 200 and first[1]["member_id"]
        assert again == first
        assert cfg.saved == [True, True] and len(cfg.agents) == 2

    @pytest.mark.asyncio
    async def test_a_repeat_naming_an_unconfigured_workspace_gets_the_same_warning(self):
        cfg = _fake_config()
        body = {
            "name": "scout",
            "kiro_agent": "kirocrew",
            "workspace": "nope",
            "request_id": self.RID,
        }
        first = await _post(body, cfg, installed=("kirocrew",))
        again = await _post(body, cfg, installed=("kirocrew",))
        assert first[0] == 200
        assert first[1].get("warnings") == [
            "workspace 'nope' is not configured; the crew shares a fallback workspace directory"
        ]
        assert again == first

    @pytest.mark.asyncio
    @pytest.mark.parametrize("repeat_id", [None, "0b9e4a1c-2d3f-4a5b-9c8d-7e6f5a4b3c2d"])
    async def test_any_other_repeat_is_still_agent_exists(self, repeat_id):
        cfg = _fake_config()
        body = {"name": "scout", "kiro_agent": "kirocrew", "request_id": self.RID}
        assert (await _post(body, cfg, installed=("kirocrew",)))[0] == 200
        repeat = {"name": "scout", "kiro_agent": "kirocrew"}
        if repeat_id is not None:
            repeat["request_id"] = repeat_id
        status, data = await _post(repeat, cfg, installed=("kirocrew",))
        assert (status, data["code"]) == (409, "agent_exists")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["", "not-a-uuid", 1, ["6f1c2b9e-3d4a-4e5f-8a7b-0c1d2e3f4a5b"]])
    async def test_a_request_id_that_is_not_a_uuid_is_refused_before_any_write(self, bad):
        cfg = _fake_config()
        body = {"name": "scout", "kiro_agent": "kirocrew", "request_id": bad}
        status, data = await _post(body, cfg, installed=("kirocrew",))
        assert (status, data["code"]) == (400, "invalid_request_id")
        assert cfg.saved == [] and cfg.agents == {}


class TestApprovalModeOnCreate:
    """``approval_mode`` on the create is written in the create's one write.

    An unset mode opens the crewmate's thread in trust
    (``MEMBER_APPROVAL_MODE_UNSET_EFFECTIVE``), so a caller that pins a tighter
    mode must never leave a record that exists, even briefly, without it.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["normal", "trust_reads", "trust"])
    async def test_a_pinned_mode_lands_in_the_single_create_write(self, mode):
        cfg = _fake_config()
        status, _ = await _post(
            {"name": "scout", "kiro_agent": "kirocrew", "approval_mode": mode},
            cfg,
            installed=("kirocrew",),
        )
        assert status == 200
        assert cfg.saved == [True]
        assert cfg.written["doc"]["agents"]["scout"]["approval_mode"] == mode

    @pytest.mark.asyncio
    async def test_an_absent_mode_stays_unset(self):
        cfg = _fake_config()
        status, _ = await _post({"name": "scout", "kiro_agent": "kirocrew"}, cfg)
        assert status == 200
        assert cfg.written["doc"]["agents"]["scout"].get("approval_mode", "") == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", ["yolo", "", "Normal", None, 1, ["normal"]])
    async def test_an_unknown_mode_is_refused_before_any_write(self, bad):
        cfg = _fake_config()
        status, data = await _post(
            {"name": "scout", "kiro_agent": "kirocrew", "approval_mode": bad}, cfg
        )
        assert status == 400
        assert data["code"] == "invalid_approval_mode"
        assert cfg.saved == []
        assert cfg.agents == {}


class TestImportedCrewmateCreate:
    """The ``crewmate.import`` card's create step, run through the real route.

    rfc-crewmate-share.md §5.4 step 1 and step 5: the press creates exactly one
    member, pinned to ``normal`` in the one write (never ``trust`` for any
    moment), with a fresh identity and the provenance stamp on its crew record.
    """

    @staticmethod
    def _import_create_body():
        from kiro_crew import change_card_catalog as catalog
        from kiro_crew.crewmate_bundle import crewmate_import_params

        bundle = {
            "crewmate": {
                "format": "kirocrew.crewmate",
                "formatVersion": 1,
                "name": "Release Captain",
                "sender": {"label": "Ana"},
            },
            "agent": {},
        }
        params = crewmate_import_params(bundle)
        preview = catalog.build_preview("crewmate.import", params, {"exists": False}, {})
        return preview["apply"][0]["body"]

    @pytest.mark.asyncio
    async def test_the_card_create_lands_one_member_in_normal_with_its_stamp(self):
        cfg = _fake_config()
        status, data = await _post(self._import_create_body(), cfg, installed=("kirocrew",))
        assert status == 200, data
        assert cfg.saved == [True]
        # Exactly one record: the crew key is the slug of the name.
        (record,) = cfg.written["doc"]["agents"].values()
        assert record["approval_mode"] == "normal"
        assert record["member_id"] and data["member_id"] == record["member_id"]
        # Its own workspace and memory store, minted by the create.
        assert record["workspace"] and record["memory_store"]
        stamp = record["imported"]
        assert {k: stamp[k] for k in ("format_version", "sender_label", "sha256")} == {
            "format_version": 1,
            "sender_label": "Ana",
            "sha256": "",
        }
        assert stamp["imported_at"].endswith("Z")
        assert not {"allowedTools", "autoApprove"} & set(record)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bad",
        [
            "x",
            {"format_version": 1},
            {"format_version": "1", "sender_label": "", "sha256": ""},
            {"format_version": 1, "sender_label": "", "sha256": "nothex"},
            {"format_version": 1, "sender_label": "a" * 65, "sha256": ""},
            # The instant is the gateway's, never the caller's.
            {"format_version": 1, "sender_label": "", "sha256": "", "imported_at": "x"},
        ],
    )
    async def test_a_malformed_stamp_is_refused_before_any_write(self, bad):
        cfg = _fake_config()
        body = {"name": "scout", "kiro_agent": "kirocrew", "imported": bad}
        status, data = await _post(body, cfg)
        assert status == 400
        assert data["code"] == "invalid_imported"
        assert cfg.saved == [] and cfg.agents == {}


class TestHeadlessAvatarDefault:
    """A create with no avatar must store the name-seeded ICON the UI posts for
    the same name, never an empty override (which renders the ghost);
    an explicitly supplied avatar is never overridden."""

    @pytest.mark.asyncio
    async def test_no_avatar_stores_the_name_seeded_icon(self):
        from kiro_crew.crew_avatar_seed import default_icon_avatar

        cfg = _fake_config()
        status, _ = await _post(
            {"name": "scout", "kiro_agent": "kirocrew"}, cfg, installed=("kirocrew",)
        )
        assert status == 200
        stored = cfg.written["doc"]["agents"]["scout"]["avatar"]
        assert stored == default_icon_avatar("scout")
        assert stored["kind"] == "icon"

    @pytest.mark.asyncio
    async def test_no_avatar_never_stores_an_empty_override(self):
        cfg = _fake_config()
        status, _ = await _post(
            {"name": "scout", "kiro_agent": "kirocrew"}, cfg, installed=("kirocrew",)
        )
        assert status == 200
        # An empty override is exactly what renders the trait ghost; a headless
        # create must never land there.
        assert cfg.written["doc"]["agents"]["scout"]["avatar"] != {}

    @pytest.mark.asyncio
    async def test_explicit_icon_avatar_is_not_overridden(self):
        cfg = _fake_config()
        chosen = {"kind": "icon", "pose": "pose-3", "bg": "#123456"}
        status, _ = await _post(
            {"name": "scout", "kiro_agent": "kirocrew", "avatar": chosen},
            cfg,
            installed=("kirocrew",),
        )
        assert status == 200
        assert cfg.written["doc"]["agents"]["scout"]["avatar"] == chosen

    @pytest.mark.asyncio
    async def test_explicit_ghost_avatar_is_not_overridden(self):
        from kiro_crew.config.sections import _safe_avatar

        cfg = _fake_config()
        ghost = {"kind": "ghost", "traits": {"eyes": "happy"}}
        status, _ = await _post(
            {"name": "scout", "kiro_agent": "kirocrew", "avatar": ghost},
            cfg,
            installed=("kirocrew",),
        )
        assert status == 200
        # The ghost the user explicitly picked stands (in its validated form);
        # only an ABSENT avatar is defaulted to a seeded icon.
        stored = cfg.written["doc"]["agents"]["scout"]["avatar"]
        assert stored == _safe_avatar(ghost)
        assert stored["kind"] == "ghost"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "ghost_reset",
        [
            {"kind": "ghost", "traits": {}},
            {"kind": "ghost", "traits": {"eyes": "", "mouth": ""}},
        ],
    )
    async def test_explicit_ghost_reset_is_not_replaced_by_the_icon(self, ghost_reset):
        """An explicit ghost RESET -- a ghost override whose traits are all empty --
        collapses to `{}` under `_safe_avatar` but is a deliberate choice of the
        name-derived ghost (the `_is_ghost_shaped` canonical reset). The icon
        default must NOT replace it; the stored avatar stays the empty-override
        reset, not a seeded icon. (A bare `{"kind": "ghost"}` with no `traits`
        key is not ghost-shaped and the handler rejects it 400 by existing design.)"""
        cfg = _fake_config()
        status, _ = await _post(
            {"name": "scout", "kiro_agent": "kirocrew", "avatar": ghost_reset},
            cfg,
            installed=("kirocrew",),
        )
        assert status == 200
        stored = cfg.written["doc"]["agents"]["scout"].get("avatar", {})
        # The reset stored as the canonical empty override -- NOT an icon.
        assert stored.get("kind") != "icon"
        assert stored in ({}, None)

    @pytest.mark.asyncio
    async def test_free_form_name_seeds_from_the_shown_label(self):
        from kiro_crew.crew_avatar_seed import default_icon_avatar

        cfg = _fake_config()
        # A free-form name becomes the crew's display label over a derived key;
        # the icon must seed from the shown label, matching the UI preview.
        status, _ = await _post(
            {"name": "Scout Ranger", "kiro_agent": "kirocrew"},
            cfg,
            installed=("kirocrew",),
        )
        assert status == 200
        agents = cfg.written["doc"]["agents"]
        (key,) = agents.keys()
        assert agents[key]["display_name"] == "Scout Ranger"
        assert agents[key]["avatar"] == default_icon_avatar("Scout Ranger")


class TestUnconfiguredWorkspaceWarning:
    """A named workspace is stored as given; an unconfigured one is warned about.

    Such a name falls back to another workspace's directory, so the create says
    so with the same line the update route answers, and nothing else changes.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "workspace, warned",
        [
            ("nope", True),
            ("shared", False),
            ("default", False),
            ("", False),
            (None, False),
        ],
    )
    async def test_only_an_unconfigured_name_is_warned_about(self, workspace, warned, tmp_path):
        cfg = _fake_config()
        cfg.workspaces["shared"] = WorkspaceConfig(dir=str(tmp_path / "shared"))
        body = {"name": "scout", "kiro_agent": "kirocrew"}
        if workspace is not None:
            body["workspace"] = workspace
        status, data = await _post(body, cfg, installed=("kirocrew",))
        assert status == 200 and data["ok"] is True
        if warned:
            assert data.get("warnings") == [
                "workspace 'nope' is not configured; "
                "the crew shares a fallback workspace directory"
            ]
            assert cfg.written["doc"]["agents"]["scout"]["workspace"] == "nope"
        else:
            assert "warnings" not in data
