"""A Bot's ``worker_environment``: the session environment its WORKERS run on.

The Bot's profile names one session environment profile; a worker it opens
through ``session_create`` is bound to it before its birth record is written. The
Bot's own chat is never moved by it. Only a Coder, Sprites or boxd profile counts,
and only for a worker on KAS. A choice that cannot be honoured refuses the create
(503 ``environment_unavailable``) and publishes no worker: it never runs on this
machine instead. A worker bound there keeps the Crew servers, so its
``work_report`` reaches its item. No remote workspace is created: ``_profiles`` is
faked and the choice store is the real one under the test home.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from chat_test_helpers import _make_state
from test_mate_worker_dispatch import crewmate  # noqa: F401 -- the Bot conductor fixture
from test_session_control_create_inherits_model import _MEMBER, _crewmate_caller, _crewmate_home

from kiro_crew.config import loader
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import KiroCrewAgentConfig
from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.dashboard.handlers import session_environments as envs
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.testing.wait import async_wait_until

_CODER = {"id": "cdr", "name": "Coder box", "provider": "coder", "workdir": "/workspace"}
_SPRITE = {"id": "spr", "name": "Sprite", "provider": "sprites", "workdir": "/work"}
_BOXD = {"id": "bxd", "name": "boxd VM", "provider": "boxd", "workdir": "/work"}
_COMPUTER = {"id": "pc", "name": "My PC", "provider": "connected_computer", "workdir": ""}


@pytest.fixture(autouse=True)
def _fresh_create_budget():
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


@pytest.fixture()
def profiles(monkeypatch):
    """Session environments on, with one profile of each provider saved."""
    monkeypatch.setenv("KIROCREW_DEV_MODE", "1")
    saved = [_CODER, _SPRITE, _BOXD, _COMPUTER]
    monkeypatch.setattr(envs, "_profiles", lambda: [dict(p) for p in saved])
    return saved


@pytest.fixture()
def spawns(monkeypatch):
    """The prewarms the create arms, by slot key; none starts."""
    armed: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.schedule_eager_spawn",
        lambda _state, slot, **_kw: armed.append(slot.key),
    )
    return armed


@pytest.fixture()
def bot(crewmate, tmp_path, monkeypatch):  # noqa: F811 -- the imported fixture
    """``pixel``'s conductor chat, whose ``session_create`` opens its own worker.

    ``make(backend, **record)`` writes *record* onto pixel's profile and runs its
    workers on *backend*, without that harness installed."""

    def make(backend: str = "kas", **record):
        state, caller, _execution = crewmate
        path = tmp_path / "config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        config["agents"]["pixel"].update(record)
        path.write_text(json.dumps(config), encoding="utf-8")
        loader._invalidate_config_cache()
        monkeypatch.setattr("kiro_crew.mate_worker.crewmate_worker_backend", lambda *_a: backend)
        monkeypatch.setattr(
            "kiro_crew.mate_worker.worker_kit_backend_refusal", lambda *_a, **_k: None
        )
        # A newborn worker has no session registered yet (the helper's is a mock).
        state.sessions.has_session = lambda _key: False
        return state, caller

    return make


def _create_audited(state, caller, monkeypatch, **kwargs):
    audits: list[dict] = []
    monkeypatch.setattr(sc, "_audit", lambda **kw: audits.append(kw))
    created = asyncio.run(
        sc.create_session(state, caller_session_key=slot_history_key(caller), **kwargs)
    )
    detail = next(a for a in audits if a["operation"] == "create")["detail"]
    return created, detail


def _choice(slot) -> str | None:
    return envs._choices().get(effective_session_key(slot))


def _create_refused(state, caller, monkeypatch, spawns, **kwargs) -> sc.SessionControlError:
    """The create fails closed: 503, no worker published, no choice, no prewarm."""
    before = set(state._slots)
    monkeypatch.setattr(sc, "_audit", lambda **_kw: None)
    with pytest.raises(sc.SessionControlError) as caught:
        asyncio.run(sc.create_session(state, caller_session_key=slot_history_key(caller), **kwargs))
    assert (caught.value.status, caught.value.code) == (503, "environment_unavailable")
    assert set(state._slots) == before
    assert spawns == []
    assert _choice(caller) is None
    return caught.value


class TestBotWorkerIsBound:
    @pytest.mark.parametrize("profile", [_CODER, _SPRITE, _BOXD], ids=lambda p: p["provider"])
    def test_the_worker_starts_on_the_bots_choice(
        self, bot, monkeypatch, profiles, spawns, profile
    ):
        state, caller = bot(worker_environment=profile["id"])

        created, detail = _create_audited(state, caller, monkeypatch)

        child = state.get_slot(created["target"])
        assert child.agent == MATE_WORKER_AGENT
        assert detail["worker_environment"] == profile["id"]
        assert _choice(child) == profile["id"]
        # Not prewarmed: a local spawn would run here, a remote one starts billed compute.
        assert child.key not in spawns

    @pytest.mark.parametrize("workers_on", ["claude", "kas"])
    def test_a_kas_child_is_bound_whatever_harness_the_workers_default_to(
        self, bot, monkeypatch, profiles, spawns, workers_on
    ):
        """The child's own harness is what can or cannot run remotely: a KAS child
        binds even when the bot's workers default to another harness."""
        state, caller = bot(backend=workers_on, worker_environment="cdr")

        created, detail = _create_audited(state, caller, monkeypatch, backend="kas")

        assert _choice(state.get_slot(created["target"])) == "cdr"
        assert detail["worker_environment"] == "cdr"

    def test_a_first_turn_racing_the_bind_finds_the_choice_recorded(
        self, bot, monkeypatch, profiles, spawns
    ):
        """The slot is in the table before the bind. A turn sent to it registers its
        cold start under the session's switch lock, and the bind takes that lock
        before it first suspends, so the turn can only see the worker on its profile."""
        from kiro_crew.llm_helpers_parts.model_fallback import slot_switch_session_lock

        state, caller = bot(worker_environment="cdr")
        monkeypatch.setattr(sc, "_audit", lambda **_kw: None)
        before = set(state._slots)
        seen: list[str | None] = []

        async def first_turn() -> None:
            # Bounded by iterations, not time: the create publishes its slot within
            # its first steps, so running out of them is the failure.
            for _ in range(10_000):
                if set(state._slots) - before:
                    break
                await asyncio.sleep(0)
            else:
                raise AssertionError("the create never published its worker")
            [key] = set(state._slots) - before
            worker = state._slots[key]
            session_key = effective_session_key(worker)
            # Admission queues the message, then waits on the lock to register.
            worker.messages.append({"role": "user", "content": "go"})
            async with slot_switch_session_lock(session_key):
                seen.append(envs._choices().get(session_key))

        async def race() -> None:
            turn = asyncio.ensure_future(first_turn())
            await sc.create_session(state, caller_session_key=slot_history_key(caller))
            await turn

        asyncio.run(race())

        assert seen == ["cdr"]

    def test_the_worker_stays_out_of_the_slot_list_until_it_is_placed(
        self, bot, monkeypatch, profiles, spawns
    ):
        """While the bind and the birth record run, the worker is under construction,
        which the slot list skips: no other tab finds it and sends it a turn."""
        from kiro_crew.dashboard.session_control_parts import session_create as create_mod

        state, caller = bot(worker_environment="cdr")
        before = set(state._slots)
        fenced_at_bind: list[bool] = []
        real_bind = create_mod._bind_child_environment

        async def watched_bind(state_, child, dispatcher, backend):
            fenced_at_bind.append(child.key in state_._slots_under_construction)
            return await real_bind(state_, child, dispatcher, backend)

        monkeypatch.setattr(sc, "_bind_child_environment", watched_bind)

        created, _detail = _create_audited(state, caller, monkeypatch)

        assert fenced_at_bind == [True]
        assert created["target"] not in state._slots_under_construction
        assert set(state._slots) - before == {created["target"]}

    def test_a_refused_bind_leaves_no_fence(self, bot, monkeypatch, profiles, spawns):
        async def refuse(*_a, **_k):
            return False

        monkeypatch.setattr(envs, "apply_default_environment", refuse)
        state, caller = bot(worker_environment="cdr")

        _create_refused(state, caller, monkeypatch, spawns)

        assert not state._slots_under_construction

    def test_the_bots_own_chat_is_never_bound(self, bot, monkeypatch, profiles, spawns):
        state, caller = bot(worker_environment="cdr")

        _create_audited(state, caller, monkeypatch)

        assert _choice(caller) is None


class TestNoChoiceStaysOnThisMachine:
    @staticmethod
    def _assert_local(state, created, spawns, detail) -> None:
        child = state.get_slot(created["target"])
        assert _choice(child) is None
        assert child.key in spawns
        assert detail["worker_environment"] == ""

    def test_a_bot_with_the_setting_empty(self, bot, monkeypatch, profiles, spawns):
        state, caller = bot()

        created, detail = _create_audited(state, caller, monkeypatch)

        self._assert_local(state, created, spawns, detail)

    def test_a_bot_starting_another_bot(self, tmp_path, monkeypatch, profiles, spawns):
        """The child runs its own profile, so the dispatcher's choice is not copied."""
        state, caller = _crewmate_caller(tmp_path, monkeypatch, worker_environment="cdr")

        created, detail = _create_audited(
            state, caller, monkeypatch, agent="peer", caller_fenced=False
        )

        self._assert_local(state, created, spawns, detail)

    def test_a_caller_that_is_no_bot(self, tmp_path, monkeypatch, profiles, spawns):
        state = _make_state(tmp_path)
        caller = state.get_or_create_slot("chat-1")

        created, detail = _create_audited(state, caller, monkeypatch)

        self._assert_local(state, created, spawns, detail)


class TestABadChoiceRefuses:
    """Fail closed: a worker the owner placed elsewhere never runs on this machine."""

    def test_a_removed_profile(self, bot, monkeypatch, profiles, spawns):
        state, caller = bot(worker_environment="gone")

        refused = _create_refused(state, caller, monkeypatch, spawns)

        assert "'gone'" in refused.message
        assert "Workers run on" in refused.message

    def test_a_dry_run_refuses_what_the_real_create_would(self, bot, monkeypatch, profiles, spawns):
        """The MCP folder walk previews the create first: a preview that passed
        would leave the folders it made empty when the real create is refused."""
        state, caller = bot(worker_environment="gone")

        _create_refused(state, caller, monkeypatch, spawns, dry_run=True)

    def test_a_dry_run_with_a_usable_choice_writes_nothing(
        self, bot, monkeypatch, profiles, spawns
    ):
        state, caller = bot(worker_environment="cdr")
        before = set(state._slots)

        preview = asyncio.run(
            sc.create_session(state, caller_session_key=slot_history_key(caller), dry_run=True)
        )

        assert preview == {"dry_run": True}
        assert set(state._slots) == before
        assert envs._choices().get(effective_session_key(caller)) is None

    def test_a_failed_birth_record_drops_the_bound_choice(self, bot, monkeypatch, profiles, spawns):
        """The bind lands before the birth record; a create that then fails retracts
        the worker and leaves no placement row for a session that never existed."""
        from kiro_crew.dashboard.session_control_parts import session_create as create_mod

        real = create_mod.drained_to_thread
        written: list[str] = []

        async def failing(fn, *args, **kwargs):
            if getattr(fn, "__name__", "") == "_persist_birth":
                written.extend(envs._choices()._read())
                raise OSError("disk full")
            return await real(fn, *args, **kwargs)

        monkeypatch.setattr(create_mod, "drained_to_thread", failing)
        monkeypatch.setattr(sc, "_audit", lambda **_kw: None)
        state, caller = bot(worker_environment="cdr")
        before = set(state._slots)

        with pytest.raises(OSError):
            asyncio.run(sc.create_session(state, caller_session_key=slot_history_key(caller)))

        assert written, "the bind had recorded a choice before the birth record"
        assert set(state._slots) == before
        assert all(envs._choices().get(key) is None for key in written)

    def test_a_create_cancelled_mid_write_leaves_no_row(self, bot, monkeypatch, profiles, spawns):
        """A cancellation that lands while the choice is being written waits for the
        write, then the retraction drops it: no row outlives the retracted worker."""
        import threading

        from kiro_crew.dashboard.session_control_parts import session_create as create_mod

        real_choices = envs._choices
        entered, release, written = threading.Event(), threading.Event(), threading.Event()
        keys: list[str] = []
        forget_saw_the_write: list[bool] = []

        class SlowSet:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def set(self, key, *args, **kwargs):
                if not (args and args[0]):
                    return self._inner.set(key, *args, **kwargs)
                keys.append(key)
                entered.set()
                if not release.wait(30):
                    raise AssertionError("the test never released the write")
                self._inner.set(key, *args, **kwargs)
                written.set()

        real_forget = create_mod._forget_child_environment

        async def watched_forget(child, dispatcher):
            # The retraction's drop: it must start only once the write has landed.
            forget_saw_the_write.append(written.is_set())
            release.set()
            await real_forget(child, dispatcher)

        monkeypatch.setattr(envs, "_choices", lambda: SlowSet(real_choices()))
        monkeypatch.setattr(sc, "_forget_child_environment", watched_forget)
        monkeypatch.setattr(sc, "_audit", lambda **_kw: None)
        state, caller = bot(worker_environment="cdr")
        before = set(state._slots)

        async def run() -> None:
            task = asyncio.ensure_future(
                sc.create_session(state, caller_session_key=slot_history_key(caller))
            )
            await async_wait_until(entered.is_set, describe=lambda: "the bind writing the choice")
            task.cancel()
            # Loop hops, not time: a create that did not wait for its write reaches
            # the retraction within these and releases the write itself.
            for _ in range(50):
                await asyncio.sleep(0)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(run())

        assert keys
        assert forget_saw_the_write == [True]
        assert set(state._slots) == before
        assert real_choices().get(keys[0]) is None

    def test_a_connected_computer_profile(self, bot, monkeypatch, profiles, spawns):
        """A person's own computer is chosen per chat, never by a Bot's setting."""
        state, caller = bot(worker_environment="pc")

        _create_refused(state, caller, monkeypatch, spawns)

    def test_a_worker_off_kas(self, bot, monkeypatch, profiles, spawns):
        """Every harness but KAS refuses a remote workspace at its first start."""
        state, caller = bot(backend="claude", worker_environment="cdr")

        refused = _create_refused(state, caller, monkeypatch, spawns)

        assert "KAS" in refused.message

    def test_session_environments_off(self, bot, monkeypatch, spawns):
        """The real `_profiles`, with the developer flag unset: nothing is offered."""
        monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
        state, caller = bot(worker_environment="cdr")

        _create_refused(state, caller, monkeypatch, spawns)

    def test_no_eligible_profile_saved(self, bot, monkeypatch, spawns):
        monkeypatch.setenv("KIROCREW_DEV_MODE", "1")
        monkeypatch.setattr(envs, "_profiles", lambda: [dict(_COMPUTER)])
        state, caller = bot(worker_environment="cdr")

        _create_refused(state, caller, monkeypatch, spawns)

    def test_a_bind_that_does_not_land(self, bot, monkeypatch, profiles, spawns):
        async def refuse(*_a, **_k):
            return False

        monkeypatch.setattr(envs, "apply_default_environment", refuse)
        state, caller = bot(worker_environment="cdr")

        _create_refused(state, caller, monkeypatch, spawns)

    def test_a_child_named_onto_another_harness(self, bot, monkeypatch, profiles, spawns):
        """The bot's workers run on KAS, but this call names Claude Code for the child."""
        state, caller = bot(worker_environment="cdr")

        refused = _create_refused(state, caller, monkeypatch, spawns, backend="claude")

        assert "KAS" in refused.message

    def test_an_id_less_bot_is_judged_by_its_own_record(
        self, tmp_path, monkeypatch, profiles, spawns
    ):
        """A legacy bot with no `member_id` is identified by its selection name, so
        its `worker_environment` applies to a KAS child it opens."""
        from kiro_crew.config.loader import member_template_id
        from kiro_crew.execution_context import (
            ExecutionContext,
            MemoryStoreRef,
            bind_session_execution,
        )

        monkeypatch.setattr(
            "kiro_crew.mate_worker.crewmate_worker_backend",
            lambda _cfg, crew=None: "kas" if crew == _MEMBER else "claude",
        )
        monkeypatch.setattr(
            "kiro_crew.mate_worker.worker_kit_backend_refusal", lambda *_a, **_k: None
        )
        state, caller = _crewmate_caller(tmp_path, monkeypatch, worker_environment="cdr")
        state.sessions.has_session = lambda _key: False
        record = KiroCrewConfig.load().agents[_MEMBER]
        id_less = ExecutionContext(
            None,
            MemoryStoreRef("default"),
            "member",
            member_template_id(record),
            "persistent",
            selection_name=_MEMBER,
        )
        legacy = state.get_or_create_slot("chat-legacy-bot", workspace=caller.workspace)
        bind_session_execution(slot_history_key(legacy), id_less, vouch=True)

        created, detail = _create_audited(state, legacy, monkeypatch, backend="kas")

        assert detail["worker_environment"] == "cdr"
        assert _choice(state.get_slot(created["target"])) == "cdr"


class TestApplyWithAProfile:
    """``apply_default_environment(profile=...)``: the named profile is bound."""

    @staticmethod
    def _slot(tmp_path, memory_mode: str):
        slot = _make_state(tmp_path).get_or_create_slot("chat-w")
        slot.memory_mode = memory_mode
        return slot

    def test_a_private_chat_takes_a_vm_profile(self, tmp_path, profiles):
        """A VM profile binds a private chat too, as on the chat's own picker."""
        slot = self._slot(tmp_path, "ephemeral")

        assert asyncio.run(envs.apply_default_environment(slot, profile="cdr")) is True
        assert _choice(slot) == "cdr"

    def test_the_profile_outranks_the_default(self, tmp_path, profiles):
        cfg = KiroCrewConfig.load()
        cfg.session_environments.default_profile = "spr"
        cfg.save()
        slot = self._slot(tmp_path, "persistent")

        assert asyncio.run(envs.apply_default_environment(slot, profile="bxd")) is True
        assert _choice(slot) == "bxd"


class TestEligibleProfiles:
    def test_the_provider_is_judged_on_the_read_the_choice_records(self, tmp_path, profiles):
        """A profile of a provider outside *allowed_providers* is refused, not recorded."""
        slot = _make_state(tmp_path).get_or_create_slot("chat-w")

        bound = asyncio.run(
            envs.apply_default_environment(
                slot, profile="cdr", allowed_providers=frozenset({"sprites"})
            )
        )

        assert bound is False
        assert _choice(slot) is None

    def test_a_worker_bind_checks_the_provider_at_bind_time(self, bot, monkeypatch, spawns):
        """`bind_worker_environment` reads the profiles once, inside the bind: an id
        re-saved as another provider after the Settings read is refused."""
        monkeypatch.setenv("KIROCREW_DEV_MODE", "1")
        monkeypatch.setattr(envs, "_profiles", lambda: [dict(_COMPUTER, id="cdr")])
        state, caller = bot(worker_environment="cdr")

        _create_refused(state, caller, monkeypatch, spawns)

    def test_kas_gets_the_vm_profiles_only(self, profiles):
        assert [p["id"] for p in envs.worker_environment_profiles("kas")] == ["cdr", "spr", "bxd"]

    @pytest.mark.parametrize("backend", ["claude", "codex", "kiro", ""])
    def test_any_other_harness_gets_none(self, profiles, backend):
        assert envs.worker_environment_profiles(backend) == []


class TestProfileWritesTheChoice:
    """``PUT /api/agents/{name}`` stores ``worker_environment``, shape-checked."""

    @pytest.fixture(autouse=True)
    def _owner_caller(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            lambda request: True,
        )

    @pytest.fixture()
    def seeded_agent(self):
        cfg = KiroCrewConfig.load()
        cfg.agents["existing"] = KiroCrewAgentConfig(
            kiro_agent="kirocrew", workspace="default", memory_store="default"
        )
        cfg.save()
        return "existing"

    @staticmethod
    def _app():
        from aiohttp import web

        from kiro_crew.dashboard.handlers import api_kirocrew_agent_update

        app = web.Application()
        app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
        return app

    @pytest.mark.asyncio
    async def test_stores_and_clears(self, seeded_agent):
        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(self._app())) as client:
            resp = await client.put(
                f"/api/agents/{seeded_agent}", json={"worker_environment": " cdr "}
            )
            assert resp.status == 200, await resp.text()
            assert KiroCrewConfig.load().agents[seeded_agent].worker_environment == "cdr"
            resp = await client.put(f"/api/agents/{seeded_agent}", json={"worker_environment": ""})
            assert resp.status == 200

        assert KiroCrewConfig.load().agents[seeded_agent].worker_environment == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", [3, None, "not an id", "-x", "x" * 65])
    async def test_a_bad_value_writes_nothing(self, seeded_agent, bad):
        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(self._app())) as client:
            resp = await client.put(
                f"/api/agents/{seeded_agent}",
                json={"workspace": "other", "worker_environment": bad},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_worker_environment"

        stored = KiroCrewConfig.load().agents[seeded_agent]
        assert stored.worker_environment == ""
        assert stored.workspace == "default"


class TestTheCardReadsIt:
    @pytest.mark.asyncio
    async def test_only_the_owner_readout_names_the_profiles(self, monkeypatch, profiles):
        """`worker_environments` rides the owner-only harness half of the readout."""
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from kiro_crew.dashboard.handlers import api_kirocrew_agent_resolved_model

        cfg = KiroCrewConfig.load()
        cfg.agents["atlas"] = KiroCrewAgentConfig(
            kiro_agent="kirocrew", workspace="default", memory_store="default"
        )
        cfg.save()
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.session_environments.bot_worker_backend",
            lambda *_a: "kas",
        )
        app = web.Application()
        app.router.add_get("/api/agents/resolved-model", api_kirocrew_agent_resolved_model)
        bodies = {}
        for owner in (True, False):
            monkeypatch.setattr(
                "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
                lambda request, owner=owner: owner,
            )
            async with TestClient(TestServer(app)) as client:
                resp = await client.get("/api/agents/resolved-model", params={"agent": "atlas"})
                bodies[owner] = await resp.json()

        assert [p["id"] for p in bodies[True]["worker_environments"]] == ["cdr", "spr", "bxd"]
        assert "worker_environments" not in bodies[False]

    @pytest.mark.asyncio
    async def test_the_roster_row_carries_the_choice(self, tmp_path, monkeypatch):
        from types import SimpleNamespace

        from aiohttp import web
        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.dashboard.handlers.members import api_members

        _crewmate_home(tmp_path, monkeypatch, worker_environment="cdr")
        app = web.Application()
        app["state"] = SimpleNamespace(owner_id="", _slots={}, conversation_log=None)
        request = make_mocked_request("GET", "/api/members", app=app)
        request["app"] = ""
        request["user"] = "local-app"

        rows = {r["name"]: r for r in json.loads((await api_members(request)).body)["members"]}

        assert rows[_MEMBER]["worker_environment"] == "cdr"
        assert rows["peer"]["worker_environment"] == ""


class TestTheWorkerKeepsTheCrewTools:
    """A Bot's worker on a VM keeps the work ledger and session control.

    The engine and the Crew servers stay on this machine; only the file and shell
    tools move to the workspace (``runtime_remote_workspace``). These run the real
    worker spec through the real remote rewrite."""

    @staticmethod
    def _remote(agent_spec: dict) -> tuple[list[str], list[str]]:
        from kiro_crew.acp.runtime import AcpRuntime

        runtime = object.__new__(AcpRuntime)
        runtime._remote_workspace = {
            "server": {"name": "workspace", "command": "bridge"},
            "workdir": "/workspace",
        }
        servers = [
            {"name": n, "command": n}
            for n in (
                "kirocrew-core",
                "kirocrew-work",
                "kirocrew-dashboard",
                "kirocrew-cron",
                "kirocrew-computer",
            )
        ]
        wire = runtime._remote_session_servers(servers)
        [agent] = runtime._remote_workspace_agents([agent_spec], wire, active_agent=None)
        return [s["name"] for s in wire], agent["tools"]

    @pytest.mark.parametrize("conducts", [False, True], ids=["plain", "conducting"])
    def test_work_and_dashboard_survive_the_remote_rewrite(self, tmp_path, monkeypatch, conducts):
        from kiro_crew import agent
        from kiro_crew.acp.kas_agents import to_client_custom_agent
        from kiro_crew.agent_files import MATE_WORKER_AGENT_FILENAME
        from kiro_crew.agent_materialization import service_agents
        from kiro_crew.config import paths

        monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path)
        service_agents._install_mate_worker_agent()
        spec = json.loads(
            (paths.mate_agents_dir() / MATE_WORKER_AGENT_FILENAME).read_text(encoding="utf-8")
        )
        # A conducting worker's start mounts session control, as the Bot's thread does.
        kas_agent = to_client_custom_agent(
            spec["name"],
            spec,
            "p",
            member_dispatch=conducts,
            session_key="dashboard_chat-w",
        )
        assert "@kirocrew-work" in kas_agent["tools"]

        wire, tools = self._remote(kas_agent)

        assert {"kirocrew-work", "kirocrew-dashboard", "workspace"} <= set(wire)
        assert not {"kirocrew-cron", "kirocrew-computer"} & set(wire)
        assert "@kirocrew-work" in tools
        assert ("@kirocrew-dashboard" in tools) is conducts
        assert not any(t.startswith("@kirocrew-cron") for t in tools)

    def test_the_workers_report_lands_on_its_item(self, bot, monkeypatch, profiles, spawns):
        """The Bot records an item, opens its worker on the Coder profile, binds it,
        and the worker's ``work_report`` (served on this machine) lands there."""
        from typing import Any
        from unittest.mock import AsyncMock

        from aiohttp import web
        from aiohttp.test_utils import make_mocked_request

        from kiro_crew import work_ledger as wl
        from kiro_crew.dashboard.handlers import work_ledger as routes

        state, caller = bot(worker_environment="cdr")
        conductor = slot_history_key(caller)

        def req(path: str, body: dict[str, Any], sk: str) -> web.Request:
            app = web.Application()
            app["state"] = state
            r = make_mocked_request("POST", path, app=app, headers={"X-Session-Key": sk})
            r["internal_auth"] = True
            r.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
            return r

        async def _recognized(*_a: Any, **_k: Any) -> None:
            return None

        routes._BOARD_LOCKS._locks.clear()
        monkeypatch.setattr(routes, "_recognize_session", _recognized)
        monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
        monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
        monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
        monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
        monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)

        async def record(body: dict[str, Any]) -> dict[str, Any]:
            resp = await routes.api_work_ledger_record(
                req("/api/work-ledger/record", body, conductor)
            )
            assert resp.status == 200, resp.text
            return json.loads(resp.text or "")

        async def goal_and_create() -> str:
            await record({"action": "goal", "goal": "triage the inbox", "round": 1})
            created = await record(
                {
                    "action": "create",
                    "title": "sort the inbox",
                    "acceptance": {"kind": "human_approval"},
                }
            )
            return created["item"]["item_id"]

        item_id = asyncio.run(goal_and_create())
        created, _detail = _create_audited(state, caller, monkeypatch)
        worker = state.get_slot(created["target"])
        assert _choice(worker) == "cdr"
        worker_key = slot_history_key(worker)

        async def bind_and_report() -> web.Response:
            await record({"action": "bind", "item_id": item_id, "worker_session_key": worker_key})
            return await routes.api_work_report(
                req(
                    "/api/work-ledger/report",
                    {"status": "done", "summary": "sorted", "artifacts": {"pr": "1"}},
                    worker_key,
                )
            )

        resp = asyncio.run(bind_and_report())

        assert resp.status == 200, resp.text
        assert wl.read_binding(worker.key) == (caller.key, item_id)
        item = wl.read_work_item(caller.key, item_id)
        assert item is not None and item.status == "done"
