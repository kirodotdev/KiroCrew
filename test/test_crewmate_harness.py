"""A crewmate's own harness pin (``agents.<name>.acp_backend``).

The properties held here:

1. The pin is one tier of the ONE selection gate (``members.select_provider_backend``):
   below an explicit ``spawn_run(backend=...)``, above the member route and the
   configured default, and every caller of the gate passes it.
2. It reaches the crewmate's own DM thread and the worker sessions it opens, and no
   other session.
3. It fails CLOSED: a pin this gateway cannot start refuses, it never runs the
   crewmate on another harness. The refusal is the pre-gate check
   (``crewmate_backend_pin``, harness-parity H17); the gate itself never raises.
4. The model pins are judged against the pinned harness at save time.
5. An unset pin leaves every answer exactly as it was.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from redaction_structured_cases import github_classic

from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

MEMBER_ID = "atlas-0123456789ab"
DM_KEY = f"dashboard:member-{MEMBER_ID}"
SELECTABLE = {"kas", "claude"}


@pytest.fixture(autouse=True)
def _selectable(_floor_monkeypatch):
    """A fixed selectable set: kiro-cli, KAS and Claude Code."""
    from kiro_crew.agent_sdk import backends

    _floor_monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset(SELECTABLE))


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    """Exercise the agent handlers past their independent owner-auth boundary."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


def _cfg(pin: str = "", member_backend: str = "kas", kas_bundle: bool = False) -> SimpleNamespace:
    """A config shaped as the gate's readers see it."""
    return SimpleNamespace(
        agent=SimpleNamespace(
            member_acp_backend=member_backend, acp_backend="kas", kas_bundle=kas_bundle
        ),
        agents={
            "atlas": KiroCrewAgentConfig(member_id=MEMBER_ID, kiro_agent="atlas", acp_backend=pin),
            "other": KiroCrewAgentConfig(member_id="other-0123456789ab", kiro_agent="other"),
        },
    )


def _startable(stored: str):
    """A pin for crewmate ``atlas`` that the pre-gate check has confirmed."""
    from kiro_crew.crewmate_harness import CrewBackendPin

    return CrewBackendPin("atlas", stored).checked()


class TestSelectionGate:
    def test_the_pin_outranks_the_member_route(self):
        from kiro_crew.members import select_provider_backend

        pin = _startable("claude")
        assert select_provider_backend(DM_KEY, "kas", "kas", crew_backend=pin) == "claude"

    def test_a_kiro_pin_runs_on_kas(self):
        from kiro_crew.members import select_provider_backend

        pin = _startable("kiro")
        assert select_provider_backend(DM_KEY, "kas", "claude", crew_backend=pin) == "kas"

    def test_an_explicit_override_still_wins(self):
        from kiro_crew.members import select_provider_backend

        pin = _startable("claude")
        assert (
            select_provider_backend(DM_KEY, "kas", "kas", backend_override="kas", crew_backend=pin)
            == "kas"
        )

    def test_no_pin_leaves_the_member_route_as_it_was(self):
        from kiro_crew.members import select_provider_backend

        assert select_provider_backend(DM_KEY, "kas", "claude", crew_backend=None) == "kas"
        assert select_provider_backend("dashboard_x", "kas", "claude", crew_backend=None) == (
            "claude"
        )

    def test_the_gate_never_raises_for_a_crew_pin(self, _floor_monkeypatch):
        """H17: the gate takes a confirmed pin and has no refusal of its own.

        Selectability is not consulted on the pin's arm at all, so even a harness
        that drops out between the check and the call cannot make the gate raise.
        """
        from kiro_crew.agent_sdk import backends
        from kiro_crew.members import select_provider_backend

        pin = _startable("claude")

        def _not_consulted():
            raise AssertionError("the gate re-judged a pin the pre-gate check confirmed")

        _floor_monkeypatch.setattr(backends, "selectable_backends", _not_consulted)
        assert select_provider_backend(DM_KEY, "kas", "kas", crew_backend=pin) == "claude"


class TestThePreGateCheck:
    """H17: an unstartable pin refuses BEFORE the gate, and never falls back."""

    @pytest.mark.parametrize("stored", ["codex", "no-such-harness"])
    def test_an_unstartable_pin_refuses_instead_of_falling_back(self, stored):
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable, crewmate_backend_pin

        with pytest.raises(CrewmateHarnessUnavailable) as raised:
            crewmate_backend_pin(_cfg(stored), DM_KEY)
        message = str(raised.value)
        assert raised.value.code == "crewmate_harness_unavailable"
        assert "atlas" in message and raised.value.stored == stored

    def test_a_harness_that_stopped_being_selectable_refuses(self, _floor_monkeypatch):
        """Saved while selectable, then denied or marked unservable: refused next turn."""
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable, crewmate_backend_pin

        cfg = _cfg("claude")
        assert crewmate_backend_pin(cfg, DM_KEY).backend == "claude"
        _floor_monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"kas"}))
        with pytest.raises(CrewmateHarnessUnavailable):
            crewmate_backend_pin(cfg, DM_KEY)

    def test_the_stored_read_names_an_unstartable_pin_without_raising(self):
        from kiro_crew.crewmate_harness import crewmate_stored_pin

        pin = crewmate_stored_pin(_cfg("codex"), DM_KEY)
        assert pin is not None and pin.stored == "codex"

    @pytest.mark.parametrize("stored", ["codex", "claude"])
    def test_the_provider_factory_refuses_before_the_gate(
        self, stored, _floor_monkeypatch, monkeypatch
    ):
        """DM chat and worker sessions are built here: the refusal lands first."""
        from kiro_crew import members
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

        cfg = KiroCrewConfig()
        cfg.agents["atlas"] = KiroCrewAgentConfig(
            member_id=MEMBER_ID, kiro_agent="atlas", acp_backend=stored
        )
        # "claude" was selectable when it was saved and has since dropped out.
        _floor_monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"kas"}))
        gate_calls: list[object] = []
        monkeypatch.setattr(members, "select_provider_choice", lambda *a, **k: gate_calls.append(a))
        factory = cfg.create_provider_factory()
        with pytest.raises(CrewmateHarnessUnavailable):
            factory(session_key=DM_KEY, agent="atlas")
        assert gate_calls == [], "the gate ran for a pin the pre-gate check refuses"


class TestExplicitBackendBeforePinCheck:
    @pytest.mark.parametrize("override", ["kas", ""])
    @pytest.mark.parametrize("worker", [False, True])
    def test_factory_override_skips_an_unstartable_pin(
        self, override, worker, monkeypatch, _floor_monkeypatch
    ):
        from kiro_crew import members
        from kiro_crew.agent_sdk import backends
        from kiro_crew.agent_sdk.drivers import acp
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

        cfg = KiroCrewConfig()
        cfg.agents["atlas"] = KiroCrewAgentConfig(
            member_id=MEMBER_ID, kiro_agent="atlas", acp_backend="claude"
        )
        key = "dashboard:override-worker" if worker else DM_KEY
        if worker:
            monkeypatch.setattr(members, "_CREWMATE_WORKER_SLOTS", set())
            monkeypatch.setattr(members, "_CREWMATE_WORKER_MEMBERS", {})
            members.note_crewmate_worker_session(key, MEMBER_ID)
        _floor_monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"kas"}))
        monkeypatch.setattr(acp, "build_acp_provider", lambda **kwargs: kwargs)
        factory = cfg.create_provider_factory()
        result = factory(session_key=key, agent="atlas", backend_override=override)
        # The removed Kiro CLI id ("") runs on KAS.
        assert result["acp_backend"] == "kas"
        with pytest.raises(CrewmateHarnessUnavailable):
            factory(session_key=key, agent="atlas")

    @pytest.mark.parametrize("override", ["kas", ""])
    def test_model_resolution_uses_override_despite_unstartable_pin(
        self, override, monkeypatch, _floor_monkeypatch
    ):
        from kiro_crew.agent_sdk import backends
        from kiro_crew.config import loader
        from kiro_crew.session_parts.policy import _session_model

        cfg = KiroCrewConfig()
        cfg.agents["atlas"] = KiroCrewAgentConfig(
            member_id=MEMBER_ID, kiro_agent="atlas", acp_backend="claude"
        )
        _floor_monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"kas"}))
        seen: list[str | None] = []

        def resolve(config, crew, *, app_name, backend):
            seen.append(backend)
            return "saved-model"

        monkeypatch.setattr(loader, "resolve_effective_model", resolve)
        assert _session_model(cfg, "atlas", session_key=DM_KEY, backend_override=override) == (
            "saved-model"
        )
        assert seen == ["kas"]
        # The default-model resolver fails soft, but never resolves a model on
        # another harness when the selecting pin cannot start. The factory refuses.
        seen.clear()
        assert _session_model(cfg, "atlas", session_key=DM_KEY) is None
        assert seen == []


class TestWhichSessionsTakeThePin:
    @pytest.mark.parametrize(
        "key",
        [
            DM_KEY,
            f"dashboard_member-{MEMBER_ID}",
            f"member-{MEMBER_ID}.memory-member-atlas-store",
        ],
    )
    def test_the_crewmates_own_thread_in_every_spelling(self, key):
        from kiro_crew.crewmate_harness import crewmate_backend_pin

        pin = crewmate_backend_pin(_cfg("claude"), key)
        assert pin is not None and (pin.crew, pin.stored) == ("atlas", "claude")

    def test_the_crewmates_worker(self):
        from kiro_crew import members
        from kiro_crew.crewmate_harness import crewmate_backend_pin

        members.note_crewmate_worker_session("dashboard:w-1", MEMBER_ID)
        pin = crewmate_backend_pin(_cfg("claude"), "dashboard:w-1")
        assert pin is not None and pin.crew == "atlas"

    def test_a_forgotten_worker_takes_no_pin(self):
        from kiro_crew import members
        from kiro_crew.crewmate_harness import crewmate_backend_pin

        members.note_crewmate_worker_session("dashboard:w-1", MEMBER_ID)
        members.forget_crewmate_worker_session("dashboard:w-1")
        assert crewmate_backend_pin(_cfg("claude"), "dashboard:w-1") is None

    @pytest.mark.parametrize("key", ["dashboard_chat-1", "subagent:abc", None, ""])
    def test_any_other_session_takes_no_pin(self, key):
        from kiro_crew.crewmate_harness import crewmate_backend_pin

        assert crewmate_backend_pin(_cfg("claude"), key) is None

    def test_another_crewmates_thread_takes_its_own_pin(self):
        from kiro_crew.crewmate_harness import crewmate_backend_pin

        assert crewmate_backend_pin(_cfg("claude"), "dashboard:member-other-0123456789ab") is None

    def test_an_unset_pin_is_none(self):
        from kiro_crew.crewmate_harness import crewmate_backend_pin

        assert crewmate_backend_pin(_cfg(""), DM_KEY) is None


class TestWorkerBackend:
    def test_the_worker_runs_on_its_crewmates_pin(self):
        from kiro_crew.mate_worker import crewmate_worker_backend

        assert crewmate_worker_backend(_cfg("claude"), "atlas") == "claude"

    def test_without_a_pin_the_member_route_decides(self):
        from kiro_crew.mate_worker import crewmate_worker_backend

        assert crewmate_worker_backend(_cfg(""), "atlas") == "kas"
        assert crewmate_worker_backend(_cfg("claude")) == "kas"

    def test_an_unstartable_pin_refuses(self):
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable
        from kiro_crew.mate_worker import crewmate_worker_backend

        with pytest.raises(CrewmateHarnessUnavailable):
            crewmate_worker_backend(_cfg("codex"), "atlas")


class TestPinnedEntitlementBackend:
    """Which harness judges a save's model pins, from the harness pin that save stores."""

    @pytest.mark.parametrize("cleared", ["", "   "], ids=["empty", "blank"])
    def test_a_cleared_pin_judges_nothing_and_never_reads_the_stored_one(self, cleared):
        from kiro_crew.crewmate_harness import pinned_entitlement_backend

        # The stored pin cannot start, so reading it would raise.
        cfg = _cfg("codex")
        assert pinned_entitlement_backend(cfg, "atlas", cleared) is None
        assert pinned_entitlement_backend(cfg, "atlas", cleared, for_workers=True) == "kas"

    def test_a_pin_about_to_be_stored_is_judged_stripped(self):
        from kiro_crew.crewmate_harness import pinned_entitlement_backend

        assert pinned_entitlement_backend(_cfg("codex"), "atlas", " claude ") == "claude"

    def test_with_no_pin_to_store_the_stored_one_judges(self):
        from kiro_crew.crewmate_harness import (
            CrewmateHarnessUnavailable,
            pinned_entitlement_backend,
        )

        assert pinned_entitlement_backend(_cfg("claude"), "atlas", None) == "claude"
        with pytest.raises(CrewmateHarnessUnavailable):
            pinned_entitlement_backend(_cfg("codex"), "atlas", None)


class TestAKiroPinOnAV3KiroCli:
    """A stored ``kiro`` pin reads as a stored ``agent.acp_backend`` does: KAS once
    the host's kiro-cli is confirmed to offer v3, whatever a saved
    ``agent.kas_bundle`` says (the decision record
    ``docs/decisions/*-a-kiro-cli-choice-runs-on-kas.md``)."""

    def test_confirmed_v3_runs_the_dm_and_the_worker_on_kas(self):
        from kiro_crew.crewmate_harness import crewmate_backend_pin
        from kiro_crew.mate_worker import crewmate_worker_backend
        from kiro_crew.members import select_provider_backend

        pin = crewmate_backend_pin(_cfg("kiro"), DM_KEY)
        assert pin is not None and pin.backend == "kas"
        assert pin.stored == "kiro"
        assert select_provider_backend(DM_KEY, "kas", "kas", crew_backend=pin) == "kas"
        assert crewmate_worker_backend(_cfg("kiro"), "atlas") == "kas"

    @pytest.mark.parametrize("saved", [False, True], ids=["saved-off", "saved-on"])
    def test_a_saved_kas_bundle_changes_nothing(self, saved):
        from kiro_crew.crewmate_harness import crewmate_backend_pin
        from kiro_crew.mate_worker import crewmate_worker_backend

        pin = crewmate_backend_pin(_cfg("kiro", kas_bundle=saved), DM_KEY)
        assert pin is not None and pin.backend == "kas"
        assert crewmate_worker_backend(_cfg("kiro", kas_bundle=saved), "atlas") == "kas"

    def test_the_catalog_names_the_harness_that_runs(self):
        from kiro_crew.dashboard.handlers import agent_catalog

        assert agent_catalog._session_backend(_cfg("kiro"), DM_KEY) == "kas"


class TestDispatchBlock:
    def test_the_operating_block_follows_the_pin(self, monkeypatch):
        from kiro_crew import context

        # KAS mounts the dispatch tools, and a "kiro" pin runs on KAS.
        assert context._member_backend_can_dispatch(_cfg("", "kas"), "atlas") is True
        assert context._member_backend_can_dispatch(_cfg("kiro", "kas"), "atlas") is True

    def test_a_kiro_pin_on_v3_dispatches_like_an_inherited_kiro(self):
        """On a confirmed v3 kiro-cli a pinned ``kiro`` runs on KAS, as an unpinned
        crewmate inheriting a stored ``kiro`` member route does, so both get the block."""
        from kiro_crew import context

        # The loader reads a stored ``kiro`` member route as KAS.
        inherited = context._member_backend_can_dispatch(_cfg("", "kas"), "atlas")
        assert context._member_backend_can_dispatch(_cfg("kiro", "kas"), "atlas") is inherited
        assert inherited is True

    def test_an_unstartable_pin_withholds_the_block(self):
        from kiro_crew import context

        assert context._member_backend_can_dispatch(_cfg("codex", "kas"), "atlas") is False


def _is_pre_gate_checked(value: ast.expr) -> bool:
    """Whether *value* is ``None``, a ``crewmate_backend_pin(...)`` call, or a
    conditional choosing between those."""
    if isinstance(value, ast.Constant) and value.value is None:
        return True
    if isinstance(value, ast.IfExp):
        return _is_pre_gate_checked(value.body) and _is_pre_gate_checked(value.orelse)
    if isinstance(value, ast.Call):
        func = value.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        return name == "crewmate_backend_pin"
    return False


class TestEveryCallerPassesThePin:
    """A reader of the selection gate that skips the pin would judge or start a
    pinned crewmate on another harness."""

    def test_every_select_provider_backend_call_names_crew_backend(self):
        root = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
        missing: list[str] = []
        unchecked: list[str] = []
        no_required_pick: list[str] = []
        calls = 0
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "select_provider_backend(" not in text and "select_provider_choice(" not in text:
                continue
            tree = ast.parse(text)
            delegations = {
                call
                for fn in ast.walk(tree)
                if isinstance(fn, ast.FunctionDef) and fn.name == "select_provider_backend"
                for call in ast.walk(fn)
                if isinstance(call, ast.Call)
            }
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name not in ("select_provider_backend", "select_provider_choice"):
                    continue
                if node in delegations:
                    # ``select_provider_backend`` handing its own arguments on.
                    continue
                calls += 1
                crew = [kw.value for kw in node.keywords if kw.arg == "crew_backend"]
                # The second pre-gate value (H3): every caller names it, ``None`` or
                # the provider factory's own ``required_pick`` parameter, never a
                # pick built at the call.
                required = [kw.value for kw in node.keywords if kw.arg == "required_pick"]
                if not required or not (
                    (isinstance(required[0], ast.Constant) and required[0].value is None)
                    or (isinstance(required[0], ast.Name) and required[0].id == "required_pick")
                ):
                    no_required_pick.append(f"{path.relative_to(root)}:{node.lineno}")
                if not crew:
                    missing.append(f"{path.relative_to(root)}:{node.lineno}")
                elif not _is_pre_gate_checked(crew[0]):
                    unchecked.append(f"{path.relative_to(root)}:{node.lineno}")
                override = next(
                    (kw.value for kw in node.keywords if kw.arg == "backend_override"), None
                )
                if override is not None and crew:
                    # A lower-priority pin must not be checked before an explicit
                    # override reaches the selection gate, Kiro's "" override
                    # included: the argument must be exactly
                    # ``crewmate_backend_pin(...) if <override> is None else None``,
                    # checked by shape, not run.
                    where = f"{path.relative_to(root)}:{node.lineno}"
                    value = crew[0]
                    assert isinstance(value, ast.IfExp), where
                    assert (
                        isinstance(value.orelse, ast.Constant) and value.orelse.value is None
                    ), where
                    test = value.test
                    assert (
                        isinstance(test, ast.Compare)
                        and len(test.ops) == 1
                        and isinstance(test.ops[0], ast.Is)
                        and ast.dump(test.left) == ast.dump(override)
                        and isinstance(test.comparators[0], ast.Constant)
                        and test.comparators[0].value is None
                    ), where
        assert calls >= 9, "the scan found too few callers to be looking at the source"
        assert missing == []
        assert no_required_pick == []
        # H17: the pin reaches the gate only as the pre-gate check's own result,
        # evaluated in the call's arguments, so an unstartable pin has already
        # refused and nothing stale or unchecked can arrive.
        assert unchecked == []


class TestConfigRoundTrip:
    def test_a_pin_survives_save_and_load(self):
        cfg = KiroCrewConfig.load()
        cfg.agents["atlas"] = KiroCrewAgentConfig(kiro_agent="kirocrew", acp_backend="claude")
        cfg.save()
        assert KiroCrewConfig.load().agents["atlas"].acp_backend == "claude"

    def test_an_unknown_value_is_kept_so_the_gate_can_refuse_it(self):
        cfg = KiroCrewConfig.load()
        cfg.agents["atlas"] = KiroCrewAgentConfig(kiro_agent="kirocrew", acp_backend="nope")
        cfg.save()
        assert KiroCrewConfig.load().agents["atlas"].acp_backend == "nope"

    def test_absent_reads_as_inherit(self):
        cfg = KiroCrewConfig.load()
        cfg.agents["atlas"] = KiroCrewAgentConfig(kiro_agent="kirocrew")
        cfg.save()
        assert KiroCrewConfig.load().agents["atlas"].acp_backend == ""


def _app(refreshed: list[str] | None = None) -> web.Application:
    from kiro_crew.dashboard.handlers import (
        api_kirocrew_agent_resolved_model,
        api_kirocrew_agent_update,
        api_kirocrew_agents,
    )

    class _Sessions:
        async def refresh_defaults(self) -> None:
            if refreshed is not None:
                refreshed.append("yes")

    app = web.Application()
    app.router.add_get("/api/agents", api_kirocrew_agents)
    app.router.add_get("/api/agents/resolved-model", api_kirocrew_agent_resolved_model)
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    app["state"] = SimpleNamespace(sessions=_Sessions(), conversation_log=None)
    return app


@pytest.fixture()
def seeded():
    cfg = KiroCrewConfig.load()
    cfg.agents["atlas"] = KiroCrewAgentConfig(
        kiro_agent="kirocrew", workspace="default", memory_store="default"
    )
    cfg.save()
    return "atlas"


class TestSave:
    @pytest.mark.asyncio
    async def test_a_selectable_harness_is_stored_and_refreshes_the_factory(self, seeded):
        refreshed: list[str] = []
        async with TestClient(TestServer(_app(refreshed))) as client:
            resp = await client.put(f"/api/agents/{seeded}", json={"acp_backend": "claude"})
            assert resp.status == 200, await resp.text()
        assert KiroCrewConfig.load().agents[seeded].acp_backend == "claude"
        assert refreshed == ["yes"]

    @pytest.mark.asyncio
    async def test_clearing_the_pin_inherits_again(self, seeded):
        async with TestClient(TestServer(_app())) as client:
            assert (
                await client.put(f"/api/agents/{seeded}", json={"acp_backend": "claude"})
            ).status == 200
            assert (await client.put(f"/api/agents/{seeded}", json={"acp_backend": ""})).status == (
                200
            )
        assert KiroCrewConfig.load().agents[seeded].acp_backend == ""

    @pytest.mark.parametrize("bad", ["codex", "nope", 3, None])
    @pytest.mark.asyncio
    async def test_a_harness_that_cannot_start_is_refused_and_nothing_is_written(self, seeded, bad):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(
                f"/api/agents/{seeded}", json={"acp_backend": bad, "description": "changed"}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_acp_backend"
        stored = KiroCrewConfig.load().agents[seeded]
        assert (stored.acp_backend, stored.description) == ("", "")

    @pytest.mark.asyncio
    async def test_the_model_is_judged_against_the_pinned_harness(self, seeded, monkeypatch):
        seen: list[str | None] = []

        def judge(model, request, provider, *, backend=None, harness_pinned=False):
            seen.append(backend)
            return "not on this harness" if backend == "claude" and model == "kiro-only" else None

        monkeypatch.setattr("kiro_crew.dashboard.handlers.agents._model_pin_rejected", judge)
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(
                f"/api/agents/{seeded}", json={"acp_backend": "claude", "model": "kiro-only"}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_model"
        assert "claude" in seen
        assert KiroCrewConfig.load().agents[seeded].acp_backend == ""

    @pytest.mark.asyncio
    async def test_a_harness_change_re_judges_the_stored_model(self, seeded, monkeypatch):
        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].model = "kiro-only"
        cfg.save()

        def judge(model, request, provider, *, backend=None, harness_pinned=False):
            return "not on this harness" if backend == "claude" and model == "kiro-only" else None

        monkeypatch.setattr("kiro_crew.dashboard.handlers.agents._model_pin_rejected", judge)
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(f"/api/agents/{seeded}", json={"acp_backend": "claude"})
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_model"
            # Picking the harness and clearing the model together is accepted.
            resp = await client.put(
                f"/api/agents/{seeded}", json={"acp_backend": "claude", "model": ""}
            )
            assert resp.status == 200
        stored = KiroCrewConfig.load().agents[seeded]
        assert (stored.acp_backend, stored.model) == ("claude", "")


class TestAHarnessChangeReloadsTheLiveChat:
    """A harness change reloads the crewmate's live DM chat, or refuses with nothing written."""

    KEY = "member-atlas-0123456789ab"

    @pytest.fixture()
    def chat(self, tmp_path, seeded, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock

        from chat_test_helpers import _make_state

        from kiro_crew.dashboard import chat_handlers

        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].display_name = " Atlas Prime "
        cfg.save()
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot(
            self.KEY, agent=seeded, mode="member", model="claude-opus-4.8"
        )
        slot.reasoning_effort = "high"
        slot._deferred_model_switch_key = f"dashboard:{self.KEY}"
        slot.append("user", "hello", "msg msg-u")
        slot.append("assistant", "hi there", "msg msg-a")
        provider = MagicMock()
        provider.turns = [False]
        provider.has_active_turn = MagicMock(
            side_effect=lambda: (
                provider.turns.pop(0) if len(provider.turns) > 1 else provider.turns[0]
            )
        )
        state.sessions.get_provider = MagicMock(return_value=provider)
        order: list[str] = []

        async def reset(key, *, skip_if_busy=False, forget_unused_start=False):
            order.append("reset")
            return not provider.turns[0]

        async def refresh():
            # The record is written before the factory is rebuilt.
            order.append("refresh:" + KiroCrewConfig.load().agents[seeded].acp_backend)

        state.sessions.reset = AsyncMock(side_effect=reset)
        state.sessions.refresh_defaults = AsyncMock(side_effect=refresh)
        eager = MagicMock(return_value=None)
        monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", eager)
        app = _app()
        app["state"] = state
        return SimpleNamespace(
            state=state, slot=slot, provider=provider, order=order, eager=eager, app=app
        )

    @pytest.fixture(params=["", "member-atlas-store"])
    def dormant(self, chat, request):
        from kiro_crew import members

        cfg = KiroCrewConfig.load()
        cfg.agents["atlas"].member_id = MEMBER_ID
        cfg.save()
        generation = request.param
        key = members.member_slot_key(MEMBER_ID, generation)
        members.write_dm_binding(MEMBER_ID, member="atlas", slot_key=key, memory_store=generation)
        log = chat.state.conversation_log
        history_key = members.member_thread_session_alias(MEMBER_ID, generation)
        log.append(history_key, "user", "keep this conversation")
        log.update_metadata(
            history_key,
            {
                "agent": "atlas",
                "model": chat.slot.model,
                "reasoning_effort": chat.slot.reasoning_effort,
                "closed": True,
                "closed_at": 1.0,
                "tab_id": "kept-tab",
            },
        )
        chat.state._slots.clear()
        chat.state.sessions.resumable_sid.return_value = "kept-session"
        return SimpleNamespace(
            chat=chat,
            log=log,
            key=key,
            history_key=history_key,
            metadata=log.get_metadata(history_key),
            messages=log.read_messages(history_key),
        )

    @staticmethod
    async def _put(app, body):
        async with TestClient(TestServer(app)) as client:
            resp = await client.put("/api/agents/atlas", json=body)
            return resp.status, await resp.json()

    def _untouched(self, chat, before):
        stored = KiroCrewConfig.load().agents["atlas"]
        assert (stored.acp_backend, stored.description) == ("", "")
        assert (chat.slot.model, chat.slot.reasoning_effort) == ("claude-opus-4.8", "high")
        assert chat.slot.messages == before
        assert all(not step.startswith("refresh") for step in chat.order)
        chat.eager.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_idle_chat_is_reloaded_onto_the_new_harness(self, chat):
        before = [dict(m) for m in chat.slot.messages]
        status, data = await self._put(chat.app, {"acp_backend": "claude", "model": ""})

        assert status == 200, data
        assert KiroCrewConfig.load().agents["atlas"].acp_backend == "claude"
        # Torn down first, then the write, then the factory rebuild, all before
        # the respawn that starts the new harness.
        assert chat.order == ["reset", "refresh:claude"]
        chat.state.sessions.reset.assert_awaited_once_with(
            f"dashboard:{self.KEY}", skip_if_busy=True, forget_unused_start=True
        )
        chat.eager.assert_called_once()
        assert chat.eager.call_args.kwargs.get("allow_resume") is True
        # The old harness's picks go; the next session inherits the record.
        assert (chat.slot.model, chat.slot.reasoning_effort) == ("", "")
        assert chat.slot._deferred_model_switch_key == ""
        assert chat.slot.jev_route is False
        # The transcript stays, plus one notice and the row saying how the
        # respawn ended.
        assert chat.slot.messages[: len(before)] == before
        assert len(chat.slot.messages) == len(before) + 2
        notice, outcome = chat.slot.messages[-2:]
        assert notice["meta"]["kind"] == "session_reload"
        assert "new agent harness" in notice["content"]
        assert outcome["meta"]["kind"] == "session_reload"

    @pytest.mark.asyncio
    async def test_a_reload_with_a_changed_effort_queues_no_second_restart(self, chat):
        from kiro_crew.config.live import ConfigChange, diff_config_docs, watch_document
        from kiro_crew.dashboard.bot_chat_follow import follow_config_change

        before = KiroCrewConfig.load()

        async def refresh(*_args, **_kwargs):
            # The config watcher's follow sees the write while the reload still runs.
            new = KiroCrewConfig.load()
            changed = diff_config_docs(watch_document(before), watch_document(new))
            follow_config_change(chat.state, ConfigChange(old=before, new=new, changed=changed))

        chat.state.sessions.refresh_defaults.side_effect = refresh
        status, data = await self._put(
            chat.app, {"acp_backend": "claude", "model": "", "reasoning_effort": "low"}
        )
        follows = [t for t in chat.state._background_tasks if t.get_name() == "bot-chat-follow"]
        await asyncio.wait_for(asyncio.gather(*follows), timeout=30)

        assert status == 200, data
        assert KiroCrewConfig.load().agents["atlas"].reasoning_effort == "low"
        chat.eager.assert_called_once()
        # The respawn already starts on the saved level: neither follow restarts it.
        assert not chat.slot._pending_reset_history_key

    @pytest.mark.asyncio
    async def test_a_reload_that_sets_the_bot_to_auto_queues_no_second_restart(self, chat):
        from kiro_crew.config.live import ConfigChange, diff_config_docs, watch_document
        from kiro_crew.dashboard.bot_chat_follow import follow_config_change

        cfg = KiroCrewConfig.load()
        cfg.agents["atlas"].model = "claude-opus-4.8"
        cfg.save()
        before = KiroCrewConfig.load()

        async def refresh(*_args, **_kwargs):
            # The config watcher's follow sees the write while the reload still runs.
            new = KiroCrewConfig.load()
            changed = diff_config_docs(watch_document(before), watch_document(new))
            follow_config_change(chat.state, ConfigChange(old=before, new=new, changed=changed))

        chat.state.sessions.refresh_defaults.side_effect = refresh
        status, data = await self._put(chat.app, {"acp_backend": "claude", "model": ""})
        follows = [t for t in chat.state._background_tasks if t.get_name() == "bot-chat-follow"]
        await asyncio.wait_for(asyncio.gather(*follows), timeout=30)

        assert status == 200, data
        assert KiroCrewConfig.load().agents["atlas"].model == ""
        chat.eager.assert_called_once()
        # The respawn already starts on Auto: neither follow restarts it.
        assert not chat.slot._pending_reset_history_key

    @pytest.mark.asyncio
    async def test_an_unchanged_harness_reloads_nothing(self, chat):
        before = [dict(m) for m in chat.slot.messages]
        status, data = await self._put(chat.app, {"acp_backend": "", "description": "changed"})

        assert status == 200, data
        assert KiroCrewConfig.load().agents["atlas"].description == "changed"
        chat.state.sessions.reset.assert_not_awaited()
        chat.eager.assert_not_called()
        assert (chat.slot.model, chat.slot.reasoning_effort) == ("claude-opus-4.8", "high")
        assert chat.slot.messages == before

    @pytest.mark.parametrize("live_dm", [False, True])
    @pytest.mark.asyncio
    async def test_a_dormant_dm_reopens_without_old_harness_picks(self, dormant, live_dm):
        from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async

        chat = dormant.chat
        if live_dm:
            chat.state.get_or_create_slot(
                "member-atlas-live", agent="atlas", mode="member", model=chat.slot.model
            )
        status, data = await self._put(chat.app, {"acp_backend": "kas", "model": ""})

        assert status == 200, data
        assert KiroCrewConfig.load().agents["atlas"].acp_backend == "kas"
        assert dormant.key not in chat.state._slots
        assert await asyncio.to_thread(dormant.log.get_metadata, dormant.history_key) == {
            **dormant.metadata,
            "model": "",
            "reasoning_effort": "",
        }
        assert (
            await asyncio.to_thread(dormant.log.read_messages, dormant.history_key)
            == dormant.messages
        )
        assert chat.state.sessions.resumable_sid(dormant.history_key) == "kept-session"
        chat.state.sessions.discard_conversation.assert_not_awaited()
        chat.state.sessions.remove.assert_not_awaited()
        if not live_dm:
            chat.state.sessions.reset.assert_not_awaited()
            chat.eager.assert_not_called()
        restored = await rehydrate_slot_from_history_async(
            chat.state, dormant.key, adopt_closed=True
        )
        assert restored is not None
        assert (restored.model, restored.reasoning_effort) == ("", "")
        assert [m["content"] for m in restored.messages] == ["keep this conversation"]

    @pytest.mark.asyncio
    async def test_an_unchanged_harness_preserves_dormant_picks(self, dormant):
        from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async

        chat = dormant.chat
        status, data = await self._put(chat.app, {"acp_backend": "", "description": "changed"})

        assert status == 200, data
        assert dormant.key not in chat.state._slots
        assert (
            await asyncio.to_thread(dormant.log.get_metadata, dormant.history_key)
            == dormant.metadata
        )
        chat.state.sessions.reset.assert_not_awaited()
        chat.eager.assert_not_called()
        restored = await rehydrate_slot_from_history_async(
            chat.state, dormant.key, adopt_closed=True
        )
        assert restored is not None
        assert (restored.model, restored.reasoning_effort) == ("claude-opus-4.8", "high")

    @pytest.mark.asyncio
    async def test_a_running_reply_refuses_and_nothing_is_written(self, chat):
        before = [dict(m) for m in chat.slot.messages]
        chat.provider.turns = [True]
        status, data = await self._put(chat.app, {"acp_backend": "claude", "description": "x"})

        assert status == 409
        assert data == {
            "error": "Atlas Prime is in the middle of a reply. Wait for it to finish, "
            "or stop it, then change the agent harness.",
            "code": "crewmate_harness_busy",
        }
        chat.state.sessions.reset.assert_not_awaited()
        self._untouched(chat, before)

    @pytest.mark.asyncio
    async def test_a_reply_that_starts_after_the_guards_refuses_and_nothing_is_written(self, chat):
        """The reset's own busy decline is the authority: the write waits for it."""
        before = [dict(m) for m in chat.slot.messages]
        chat.provider.turns = [False, True]
        status, data = await self._put(chat.app, {"acp_backend": "claude", "description": "x"})

        assert status == 409
        assert data["code"] == "crewmate_harness_busy"
        assert chat.order == ["reset"]
        self._untouched(chat, before)

    @pytest.mark.asyncio
    async def test_running_sub_agents_refuse_and_nothing_is_written(self, chat, monkeypatch):
        from kiro_crew.dashboard import chat_handlers

        async def _children(*_a, **_kw):
            return chat_handlers.web.json_response(
                {"error": "sub-agents are running", "code": "slot_subagents_running"}, status=409
            )

        monkeypatch.setattr(chat_handlers, "_subagents_attached_response", _children)
        before = [dict(m) for m in chat.slot.messages]
        status, data = await self._put(chat.app, {"acp_backend": "claude", "description": "x"})

        assert status == 409
        assert data == {
            "error": "Atlas Prime has sub-agents running. Wait for them to finish, "
            "or stop them, then change the agent harness.",
            "code": "crewmate_harness_busy",
        }
        chat.state.sessions.reset.assert_not_awaited()
        self._untouched(chat, before)

    @pytest.mark.asyncio
    async def test_a_label_the_roster_would_mask_is_never_echoed(self, chat):
        secret = "Atlas " + github_classic(seed=20)  # a checksummed GitHub token
        cfg = KiroCrewConfig.load()
        cfg.agents["atlas"].display_name = secret
        cfg.save()
        chat.provider.turns = [True]
        status, data = await self._put(chat.app, {"acp_backend": "claude"})

        assert status == 409
        assert secret not in data["error"]
        assert data["error"].startswith("atlas is in the middle of a reply.")

    @pytest.mark.asyncio
    async def test_a_second_live_chat_refuses_before_any_teardown(self, chat):
        other = chat.state.get_or_create_slot(
            "member-atlas-second", agent="atlas", mode="member", model="claude-opus-4.8"
        )
        other.append("user", "second chat", "msg msg-s")
        before = [dict(m) for m in chat.slot.messages]
        other_before = [dict(m) for m in other.messages]
        status, data = await self._put(chat.app, {"acp_backend": "claude", "description": "x"})

        assert status == 409
        assert data == {
            "error": "Atlas Prime has more than one chat open. Close the Bot's other chat, "
            "then change the agent harness.",
            "code": "crewmate_harness_busy",
        }
        chat.state.sessions.reset.assert_not_awaited()
        chat.provider.has_active_turn.assert_not_called()
        assert chat.order == []
        assert other.messages == other_before
        assert other.model == "claude-opus-4.8"
        self._untouched(chat, before)

    @pytest.mark.asyncio
    async def test_an_approval_conflict_refuses_before_the_chat_is_torn_down(
        self, chat, monkeypatch
    ):
        """Another process sets Normal after the handler read; the save is refused
        with the permission conflict before the live chat is reloaded."""
        from kiro_crew.dashboard import chat_handlers

        real_key = chat_handlers.effective_session_key
        wrote: list[bool] = []

        def cli_write_then_key(slot):
            if not wrote:
                wrote.append(True)
                other = KiroCrewConfig.load()
                other.agents["atlas"].approval_mode = "normal"
                other.save()
            return real_key(slot)

        monkeypatch.setattr(chat_handlers, "effective_session_key", cli_write_then_key)
        before = [dict(m) for m in chat.slot.messages]
        status, data = await self._put(
            chat.app,
            {"acp_backend": "claude", "approval_mode": "trust", "expected_approval_mode": ""},
        )

        assert status == 409
        assert data == {
            "error": "the permission changed since it was read",
            "code": "approval_mode_conflict",
            "approval_mode": "normal",
        }
        assert wrote == [True]
        chat.state.sessions.reset.assert_not_awaited()
        assert chat.order == []
        assert KiroCrewConfig.load().agents["atlas"].approval_mode == "normal"
        self._untouched(chat, before)

    @pytest.mark.asyncio
    async def test_a_masked_starter_refuses_before_the_chat_is_torn_down(self, chat, monkeypatch):
        """Another process saves a starter the API would mask after the handler
        read; the Owner route's starters list is refused before the live chat is
        reloaded."""
        from kiro_crew.dashboard import chat_handlers
        from kiro_crew.dashboard.handlers.update_request_keys import REQ_REFUSE_MASKED_STARTERS

        masked = "Use " + github_classic(seed=21)
        real_key = chat_handlers.effective_session_key
        wrote: list[bool] = []

        def cli_write_then_key(slot):
            if not wrote:
                wrote.append(True)
                other = KiroCrewConfig.load()
                other.agents["atlas"].starters = ["Plan my day", masked]
                other.save()
            return real_key(slot)

        @web.middleware
        async def arm(request, handler):
            request[REQ_REFUSE_MASKED_STARTERS] = True
            return await handler(request)

        chat.app.middlewares.append(arm)
        monkeypatch.setattr(chat_handlers, "effective_session_key", cli_write_then_key)
        before = [dict(m) for m in chat.slot.messages]
        status, data = await self._put(chat.app, {"acp_backend": "claude", "starters": ["Next"]})

        assert status == 409, data
        assert data["code"] == "starters_masked"
        assert wrote == [True]
        chat.state.sessions.reset.assert_not_awaited()
        assert chat.order == []
        assert KiroCrewConfig.load().agents["atlas"].starters == ["Plan my day", masked]
        self._untouched(chat, before)

    @pytest.mark.parametrize("bound", [False, True])
    @pytest.mark.asyncio
    async def test_with_no_live_chat_it_is_a_plain_save(self, chat, bound):
        from kiro_crew import members

        slug = members.member_slug("atlas", KiroCrewConfig.load())
        if bound:
            await asyncio.to_thread(
                members.write_dm_binding,
                slug,
                member="atlas",
                slot_key=members.member_slot_key(slug),
            )
        history_key = members.member_thread_session_alias(slug)
        assert not await asyncio.to_thread(chat.state.conversation_log.has_log, history_key)
        chat.state._slots.clear()
        status, data = await self._put(chat.app, {"acp_backend": "claude"})

        assert status == 200, data
        assert KiroCrewConfig.load().agents["atlas"].acp_backend == "claude"
        chat.state.sessions.reset.assert_not_awaited()
        chat.eager.assert_not_called()
        assert not await asyncio.to_thread(chat.state.conversation_log.has_log, history_key)
        assert chat.state._slots == {}
        assert chat.order == ["refresh:claude"]


#: The real model pins ``stranded`` stores beside its unstartable harness.
STRANDED_PINS = {"model": "stored-model", "worker_model": "stored-worker"}


@pytest.fixture()
def stranded(seeded):
    """``atlas`` pinned to a harness that has since stopped being selectable."""
    cfg = KiroCrewConfig.load()
    cfg.agents[seeded].acp_backend = "codex"
    cfg.agents[seeded].model = STRANDED_PINS["model"]
    cfg.agents[seeded].worker_model = STRANDED_PINS["worker_model"]
    cfg.save()
    return seeded


class TestSaveWithAnUnstartableStoredPin:
    @pytest.mark.parametrize(
        "body",
        [
            {"description": "changed", "model": ""},
            {"description": "changed", "model": "auto"},
            {"description": "changed", "model": "", "worker_model": ""},
            {"description": "changed", "worker_model": "auto"},
        ],
    )
    @pytest.mark.asyncio
    async def test_an_unrelated_edit_with_an_inherited_model_is_saved(self, stranded, body):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(f"/api/agents/{stranded}", json=body)
            assert resp.status == 200, await resp.text()
        stored = KiroCrewConfig.load().agents[stranded]
        assert (stored.acp_backend, stored.description) == ("codex", "changed")

    @pytest.mark.parametrize("field", ["model", "worker_model"])
    @pytest.mark.asyncio
    async def test_a_real_model_pin_is_refused(self, stranded, field):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(
                f"/api/agents/{stranded}", json={"description": "changed", field: "some-model"}
            )
            assert resp.status in (400, 409)
            assert "crewmate_harness_unavailable" in (await resp.json())["error"]
        stored = KiroCrewConfig.load().agents[stranded]
        assert (stored.description, getattr(stored, field)) == ("", STRANDED_PINS[field])

    @pytest.mark.parametrize(
        "pins",
        [
            {"model": STRANDED_PINS["model"]},
            {"worker_model": STRANDED_PINS["worker_model"]},
            STRANDED_PINS,
        ],
    )
    @pytest.mark.asyncio
    async def test_an_unrelated_edit_resending_the_stored_models_is_saved(self, stranded, pins):
        """The editor re-sends the stored pins with every save; unchanged, they judge nothing."""
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(
                f"/api/agents/{stranded}", json={"description": "changed", **pins}
            )
            assert resp.status == 200, await resp.text()
        stored = KiroCrewConfig.load().agents[stranded]
        assert (stored.acp_backend, stored.description) == ("codex", "changed")
        assert (stored.model, stored.worker_model) == tuple(STRANDED_PINS.values())

    @pytest.mark.asyncio
    async def test_a_harness_move_still_judges_unchanged_models(self, stranded, monkeypatch):
        probed: list[str] = []
        judged: list[str] = []

        async def probe(model, *args, **kwargs):
            probed.append(model)
            return None

        def judge(model, *args, **kwargs):
            judged.append(model)
            return "not served here"

        monkeypatch.setattr("kiro_crew.dashboard.handlers.agents._revalidate_crew_pin", probe)
        monkeypatch.setattr("kiro_crew.dashboard.handlers.agents._model_pin_rejected", judge)
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(
                f"/api/agents/{stranded}", json={"acp_backend": "claude", **STRANDED_PINS}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_model"
        assert probed == list(STRANDED_PINS.values())
        assert judged == [STRANDED_PINS["model"]]
        assert KiroCrewConfig.load().agents[stranded].acp_backend == "codex"

    @pytest.mark.asyncio
    async def test_a_harness_only_move_reads_the_evidence_for_the_stored_models(
        self, stranded, monkeypatch
    ):
        """The locked check judges them, so it must not judge them on no evidence."""
        probed: list[tuple[str, bool, str]] = []

        async def probe(model, request, *, for_workers=False, crew="", acp_backend=None):
            probed.append((model, for_workers, acp_backend))
            return None

        def judge(model, *args, **kwargs):
            assert len(probed) == 2
            return "not served here"

        monkeypatch.setattr("kiro_crew.dashboard.handlers.agents._revalidate_crew_pin", probe)
        monkeypatch.setattr("kiro_crew.dashboard.handlers.agents._model_pin_rejected", judge)
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(f"/api/agents/{stranded}", json={"acp_backend": "claude"})
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_model"
        assert probed == [
            (STRANDED_PINS["model"], False, "claude"),
            (STRANDED_PINS["worker_model"], True, "claude"),
        ]

    @pytest.mark.asyncio
    async def test_a_harness_only_move_waits_while_the_model_list_is_re_read(
        self, stranded, monkeypatch
    ):
        """Not ``invalid_model``: a caller clears a stored model on that answer."""
        from kiro_crew.dashboard.handlers.core import _ROLE_PIN_REVALIDATING

        async def probe(*args, **kwargs):
            return _ROLE_PIN_REVALIDATING

        monkeypatch.setattr("kiro_crew.dashboard.handlers.agents._revalidate_crew_pin", probe)
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(f"/api/agents/{stranded}", json={"acp_backend": "claude"})
            assert resp.status == 503
            assert (await resp.json())["code"] == "model_list_revalidating"
        stored = KiroCrewConfig.load().agents[stranded]
        assert (stored.acp_backend, stored.model) == ("codex", STRANDED_PINS["model"])

    @pytest.mark.parametrize("field", ["model", "worker_model"])
    @pytest.mark.asyncio
    async def test_the_locked_check_refuses_a_real_pin(self, stranded, field, monkeypatch):
        """With the pre-lock probe out of the way (it skips some values), the locked
        check still refuses: the pin has no harness to be judged against."""

        async def no_probe(*args, **kwargs):
            return None

        monkeypatch.setattr("kiro_crew.dashboard.handlers.agents._revalidate_crew_pin", no_probe)
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(f"/api/agents/{stranded}", json={field: "some-model"})
            assert resp.status == 409
            assert (await resp.json())["code"] == "crewmate_harness_unavailable"
        assert getattr(KiroCrewConfig.load().agents[stranded], field) == STRANDED_PINS[field]

    @pytest.mark.asyncio
    async def test_moving_to_an_unstartable_harness_is_refused(self, stranded):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(
                f"/api/agents/{stranded}", json={"acp_backend": "nope", "model": ""}
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_acp_backend"
        assert KiroCrewConfig.load().agents[stranded].acp_backend == "codex"

    @pytest.mark.asyncio
    async def test_clearing_the_pin_is_saved(self, stranded):
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(
                f"/api/agents/{stranded}", json={"acp_backend": "", "model": ""}
            )
            assert resp.status == 200, await resp.text()
        assert KiroCrewConfig.load().agents[stranded].acp_backend == ""

    @pytest.mark.parametrize("raw", ["", "auto"])
    def test_the_cli_stores_an_inherited_model(self, raw):
        from kiro_crew.cli_commands_agent import _agent_model_or_exit

        cfg = _cfg("codex")
        cfg.agent.provider = "acp"
        assert _agent_model_or_exit(raw, cfg, "atlas") == ""

    def test_the_cli_refuses_a_real_model_pin(self, capsys):
        from kiro_crew.cli_commands_agent import _agent_model_or_exit

        cfg = _cfg("codex")
        cfg.agent.provider = "acp"
        with pytest.raises(SystemExit):
            _agent_model_or_exit("some-model", cfg, "atlas")
        assert "crewmate_harness_unavailable" in capsys.readouterr().err


class TestReadPath:
    @pytest.mark.asyncio
    async def test_the_owner_readout_names_the_pin_and_the_harness(self, seeded):
        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].acp_backend = "claude"
        cfg.save()
        async with TestClient(TestServer(_app())) as client:
            body = await (
                await client.get("/api/agents/resolved-model", params={"agent": seeded})
            ).json()
        assert body["acp_backend"] == "claude"
        assert body["harness"] == "claude"
        # What Inherited would give stays named while a harness is pinned.
        assert body["inherited_harness"] in {"kas", "kiro"}
        # Kiro CLI is selectable but not crewmate-capable (no session control),
        # so the picker does not offer it.
        assert body["harnesses"] == ["claude", "kas"]
        assert set(body["worker_harnesses"]) == {"kas", "claude"}

    @pytest.mark.asyncio
    async def test_the_bots_list_judges_a_pinned_crews_model_on_its_harness(self, seeded):
        # A model only the pinned harness lists is the Bot's own in the Bots list,
        # as in the editor's readout, though the Settings harness would drop it.
        from kiro_crew import model_registry
        from kiro_crew.agent_sdk.capabilities import capabilities_for

        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].acp_backend = "claude"
        cfg.agents[seeded].model = "harness-only-model"
        cfg.save()
        model_registry.refresh_advertised_models(
            capabilities_for(cfg.agent.acp_backend).model_id_namespace, ["settings-only-model"]
        )
        model_registry.refresh_advertised_models(
            capabilities_for("claude").model_id_namespace, ["harness-only-model"]
        )
        async with TestClient(TestServer(_app())) as client:
            rows = (await (await client.get("/api/agents")).json())["agents"]
            body = await (
                await client.get("/api/agents/resolved-model", params={"agent": seeded})
            ).json()
        assert body["agent_model"] is True
        assert next(r for r in rows if r["name"] == seeded)["own_model"] == "harness-only-model"

    @pytest.mark.asyncio
    async def test_a_kiro_pin_on_v3_reads_as_stored_and_runs_on_kas(self, seeded):

        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].acp_backend = "kiro"
        cfg.save()
        async with TestClient(TestServer(_app())) as client:
            body = await (
                await client.get("/api/agents/resolved-model", params={"agent": seeded})
            ).json()
        assert body["acp_backend"] == "kiro"
        assert body["harness"] == "kas"

    @pytest.mark.asyncio
    async def test_an_unstartable_pin_is_reported_not_hidden(self, seeded):
        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].acp_backend = "codex"
        cfg.save()
        async with TestClient(TestServer(_app())) as client:
            body = await (
                await client.get("/api/agents/resolved-model", params={"agent": seeded})
            ).json()
        assert body["acp_backend"] == "codex"
        assert body["harness"] == ""
        assert "crewmate_harness_unavailable" in body["harness_error"]

    @staticmethod
    def _member_route_cfg(member, monkeypatch):
        """A config whose member route is *member*, with a kiro-cli model configured."""
        from kiro_crew import model_registry
        from kiro_crew.agent_sdk import backends
        from kiro_crew.agent_sdk.capabilities import capabilities_for

        monkeypatch.setattr(
            backends, "selectable_backends", lambda: frozenset(SELECTABLE | {member})
        )
        cfg = KiroCrewConfig.load()
        cfg.agent.model = "claude-opus-5.5"
        # save() does not write the harness fields, so the handler reads this copy.
        cfg.agent.member_acp_backend = member
        model_registry.refresh_advertised_models("acp", ["claude-opus-5.5"])
        model_registry.refresh_advertised_models(
            capabilities_for(member).model_id_namespace, ["anthropic/claude-haiku-4-5"]
        )
        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
        return cfg

    @staticmethod
    async def _readout(crew):
        async with TestClient(TestServer(_app())) as client:
            return await (
                await client.get("/api/agents/resolved-model", params={"agent": crew})
            ).json()

    @pytest.mark.parametrize("member", ["goose", "pi"])
    @pytest.mark.asyncio
    async def test_an_inherited_crew_names_the_model_its_member_route_resolves(
        self, seeded, member, _floor_monkeypatch
    ):
        # `model` is resolved on the configured backend; an enrolled crew's
        # sessions resolve on the member route, where a kiro-cli id falls out of scope.
        cfg = self._member_route_cfg(member, _floor_monkeypatch)
        cfg.agents[seeded].member_id = MEMBER_ID
        body = await self._readout(seeded)
        assert body["acp_backend"] == ""
        assert body["harness"] == member
        assert body["model"] == "claude-opus-5.5"
        # The kiro-cli id is out of that harness's scope, so the harness picks.
        assert body.get("harness_model") == ""

    @pytest.mark.asyncio
    async def test_the_bots_list_judges_an_unpinned_crews_model_on_its_member_route(
        self, seeded, _floor_monkeypatch
    ):
        # An id only the member route lists is the Bot's own, though Settings drops it.
        cfg = self._member_route_cfg("goose", _floor_monkeypatch)
        cfg.agents[seeded].member_id = MEMBER_ID
        cfg.agents[seeded].model = "anthropic/claude-haiku-4-5"
        async with TestClient(TestServer(_app())) as client:
            rows = (await (await client.get("/api/agents")).json())["agents"]
        row = next(r for r in rows if r["name"] == seeded)
        assert row["own_model"] == "anthropic/claude-haiku-4-5"

    @pytest.mark.asyncio
    async def test_the_bots_list_judges_a_crew_without_a_member_id_on_the_settings_harness(
        self, seeded, _floor_monkeypatch
    ):
        # Its chats start on the Settings harness, which drops an id only the member route lists.
        cfg = self._member_route_cfg("goose", _floor_monkeypatch)
        cfg.default_agent = seeded
        cfg.agents[seeded].model = "anthropic/claude-haiku-4-5"
        async with TestClient(TestServer(_app())) as client:
            rows = (await (await client.get("/api/agents")).json())["agents"]
        assert next(r for r in rows if r["name"] == seeded)["own_model"] == ""

    @pytest.mark.asyncio
    async def test_the_default_crew_is_judged_on_the_configured_backend(
        self, seeded, _floor_monkeypatch
    ):
        # Its main chats are not member sessions, so they start on agent.acp_backend.
        cfg = self._member_route_cfg("goose", _floor_monkeypatch)
        cfg.default_agent = seeded
        body = await self._readout(seeded)
        # The Harness row reads as main does; readers fall back to `model`.
        assert body["harness"] == body["inherited_harness"] == "goose"
        assert "harness_model" not in body
        assert body["model"] == "claude-opus-5.5"

    @pytest.mark.asyncio
    async def test_a_template_only_crew_is_judged_on_the_configured_backend(
        self, _floor_monkeypatch
    ):
        cfg = self._member_route_cfg("goose", _floor_monkeypatch)
        cfg.agents["scout"] = KiroCrewAgentConfig(
            kiro_agent="kirocrew", workspace="default", memory_store="default"
        )
        body = await self._readout("scout")
        assert body["harness"] == body["inherited_harness"] == "goose"
        assert "harness_model" not in body
        assert body["model"] == "claude-opus-5.5"

    @pytest.mark.asyncio
    async def test_a_dm_only_crew_without_a_member_id_keeps_mains_readout(self, _floor_monkeypatch):
        # No function maps such a crew to its DM key, so the readout claims nothing new.
        from kiro_crew.members_parts.dm_bindings import write_dm_binding
        from kiro_crew.members_parts.member_sessions import member_slot_key

        cfg = self._member_route_cfg("goose", _floor_monkeypatch)
        cfg.agents["assistant"] = KiroCrewAgentConfig(
            kiro_agent="kirocrew", workspace="default", memory_store="default"
        )
        write_dm_binding("assistant", member="assistant", slot_key=member_slot_key("assistant"))
        body = await self._readout("assistant")
        assert "harness_model" not in body
        assert body["model"] == "claude-opus-5.5"

    @pytest.mark.asyncio
    async def test_an_enrolled_default_crew_is_judged_by_its_dm(self, seeded, _floor_monkeypatch):
        cfg = self._member_route_cfg("goose", _floor_monkeypatch)
        cfg.agents[seeded].member_id = MEMBER_ID
        cfg.default_agent = seeded
        body = await self._readout(seeded)
        assert body["harness"] == "goose"
        assert body.get("harness_model") == ""

    @pytest.mark.asyncio
    async def test_an_enrolled_pinned_crew_is_judged_on_its_pin(self, seeded, _floor_monkeypatch):
        # The pin outranks the member route on the crew's DM key.
        cfg = self._member_route_cfg("goose", _floor_monkeypatch)
        cfg.agents[seeded].member_id = MEMBER_ID
        cfg.agents[seeded].acp_backend = "claude"
        body = await self._readout(seeded)
        assert body["harness"] == "claude"
        assert body["inherited_harness"] == "goose"
        assert body.get("harness_model") == body["model"] == "claude-opus-5.5"

    @pytest.mark.asyncio
    async def test_a_pinned_crew_names_the_same_model_twice(self, seeded):
        cfg = KiroCrewConfig.load()
        cfg.agent.model = "claude-opus-5.5"
        cfg.agents[seeded].acp_backend = "claude"
        cfg.save()
        async with TestClient(TestServer(_app())) as client:
            body = await (
                await client.get("/api/agents/resolved-model", params={"agent": seeded})
            ).json()
        # Not enrolled: `model` already names the pinned harness's model.
        assert "harness_model" not in body
        assert body["model"] == "claude-opus-5.5"

    @pytest.mark.asyncio
    async def test_a_non_owner_readout_carries_no_harness_fields(self, seeded, monkeypatch):
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            lambda request: False,
        )
        async with TestClient(TestServer(_app())) as client:
            body = await (
                await client.get("/api/agents/resolved-model", params={"agent": seeded})
            ).json()
        assert "acp_backend" not in body and "harness" not in body

    @pytest.mark.asyncio
    async def test_the_roster_leaves_the_pin_out(self, seeded):
        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].acp_backend = "claude"
        cfg.save()
        async with TestClient(TestServer(_app())) as client:
            rows = await (await client.get("/api/agents")).json()
        rows = rows if isinstance(rows, list) else rows.get("agents", [])
        assert rows and all("acp_backend" not in row for row in rows)


class TestHotReload:
    @pytest.mark.asyncio
    async def test_a_pin_edited_outside_the_editor_rebuilds_the_factory(self):
        from kiro_crew.session_parts import config_apply

        refreshed: list[object] = []

        class _Manager:
            _CONFIG_SECTIONS = config_apply._CONFIG_SECTIONS
            _FACTORY_CONFIG_PATHS = config_apply._FACTORY_CONFIG_PATHS

            async def refresh_defaults(self, cfg=None):
                refreshed.append(cfg)

        new = SimpleNamespace(degraded_sections=frozenset())
        change = SimpleNamespace(
            new=new,
            changed=frozenset({"agents.atlas.acp_backend"}),
            touched=lambda *prefixes: False,
            under=lambda prefix: frozenset({"agents.atlas.acp_backend"}),
        )
        await config_apply._on_config_change(_Manager(), change)
        assert refreshed == [new]


class TestALiveBotChatFollowsItsHarness:
    """The rebuilt factory reaches new sessions only, so the Bot's own chat whose live
    session runs another harness than a new one would start on takes the slot reset."""

    @pytest.mark.parametrize(
        "chat, pin, member_backend, live, reset",
        [
            # The Bot follows the Settings harness, which moved off the live one.
            (f"member-{MEMBER_ID}", "", "claude", "kas", True),
            (f"member-{MEMBER_ID}", "", "kas", "kas", False),
            # The Bot's own pin outranks Settings, from any writer.
            (f"member-{MEMBER_ID}", "claude", "kas", "claude", False),
            (f"member-{MEMBER_ID}", "claude", "kas", "kas", True),
            # A pin this gateway cannot start resets nothing.
            (f"member-{MEMBER_ID}", "codex", "kas", "kas", False),
            # Any other chat keeps the session it runs.
            ("w", "", "claude", "kas", False),
        ],
    )
    def test_the_next_turn_resets_it_onto_the_harness(
        self, tmp_path, chat, pin, member_backend, live, reset
    ):
        from chat_test_helpers import _make_state

        from kiro_crew.agent_sdk.capabilities import capabilities_for
        from kiro_crew.dashboard.chat_runner import _live_session_off_slot_backend

        cfg = self._config(pin, member_backend)
        state = _make_state(tmp_path)
        mode = "member" if chat.startswith("member-") else ""
        slot = state.get_or_create_slot(chat, agent="atlas", mode=mode)
        provider = SimpleNamespace(capabilities=capabilities_for(live))
        state.sessions = SimpleNamespace(
            get_provider=lambda key: provider, _cfg=cfg, _factory_cfg=cfg
        )

        assert _live_session_off_slot_backend(state, slot) is reset

    @pytest.mark.parametrize(
        "factory_backend, adopted_backend, reset",
        [
            ("kas", "claude", False),
            ("claude", "kas", True),
        ],
    )
    def test_it_asks_the_config_the_factory_was_built_from(
        self, tmp_path, factory_backend, adopted_backend, reset
    ):
        """A change outside the factory's paths adopts ``_cfg`` alone, and the claim
        starts through the factory: judged on ``_cfg`` the chat would reset on every turn."""
        from chat_test_helpers import _make_state

        from kiro_crew.agent_sdk.capabilities import capabilities_for
        from kiro_crew.dashboard.chat_runner import _live_session_off_slot_backend

        state = _make_state(tmp_path)
        slot = state.get_or_create_slot(f"member-{MEMBER_ID}", agent="atlas", mode="member")
        provider = SimpleNamespace(capabilities=capabilities_for("kas"))
        state.sessions = SimpleNamespace(
            get_provider=lambda key: provider,
            _cfg=self._config("", adopted_backend),
            _factory_cfg=self._config("", factory_backend),
        )

        assert _live_session_off_slot_backend(state, slot) is reset

    @staticmethod
    def _config(pin: str, member_backend: str) -> KiroCrewConfig:
        cfg = KiroCrewConfig()
        cfg.agent.acp_backend = "kas"
        cfg.agent.member_acp_backend = member_backend
        cfg.agents["atlas"] = KiroCrewAgentConfig(
            member_id=MEMBER_ID, kiro_agent="atlas", acp_backend=pin
        )
        return cfg


class TestModelsRoute:
    """``GET /api/models?backend=``: the asked harness names its own catalog route."""

    def _config(self, acp_backend: str, kas_bundle: bool) -> SimpleNamespace:
        return SimpleNamespace(
            agent=SimpleNamespace(acp_backend=acp_backend, kas_bundle=kas_bundle)
        )

    @pytest.mark.parametrize(
        "installed, bundle, asked, expected",
        [
            ("claude", True, "kas", ("kas", True)),
            ("kas", True, "kiro", ("kas", True)),
            ("kas", False, "kas", ("kas", True)),
            ("kas", True, "claude", ("claude", False)),
        ],
    )
    def test_the_asked_harness_decides_the_bundle_route(self, installed, bundle, asked, expected):
        from kiro_crew.crewmate_harness import models_route

        assert models_route(self._config(installed, bundle), {"backend": asked}) == expected

    @pytest.mark.parametrize("asked", ["codex", ""])
    def test_an_unselectable_harness_is_refused(self, asked):
        from kiro_crew.crewmate_harness import models_route

        assert models_route(self._config("kas", False), {"backend": asked}) is None

    def test_no_query_keeps_the_installation_route(self, monkeypatch):
        from kiro_crew.agent_sdk import kas_bundle
        from kiro_crew.crewmate_harness import models_route

        monkeypatch.setattr(kas_bundle, "kas_bundle_route", lambda: True)
        assert models_route(self._config("kas", True), {}) == ("kas", True)


class TestWorkerInheritsThePinnedModel:
    """A worker on its crewmate's pinned harness keeps the model chosen for it."""

    def test_a_model_chosen_for_the_pin_follows_the_worker(self):
        from kiro_crew.dashboard.session_control_parts.session_create import (
            _inherited_pin_foreign_to_child,
        )

        reason = _inherited_pin_foreign_to_child(
            "claude-opus-5", _cfg("claude"), "claude", validated_for_worker=False, crew="atlas"
        )
        assert reason is None

    def test_without_a_pin_the_member_route_still_decides(self):
        from kiro_crew.dashboard.session_control_parts.session_create import (
            _inherited_pin_foreign_to_child,
        )

        reason = _inherited_pin_foreign_to_child(
            "claude-opus-5", _cfg(""), "claude", validated_for_worker=False, crew="atlas"
        )
        assert reason is not None and "(kas)" in reason


class TestHarnessNames:
    """No harness reaches a person as its raw id."""

    def test_every_known_harness_has_a_readable_name(self):
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_KNOWN, backend_to_stored
        from kiro_crew.crewmate_harness import harness_label

        # goose spells its own name in lower case; every other name differs from its id.
        for backend in ACP_BACKENDS_KNOWN:
            stored = backend_to_stored(backend)
            label = harness_label(stored)
            assert "'" not in label and (label != stored or stored == "goose"), stored

    def test_harness_names_cover_every_known_backend(self):
        """The dashboard's lookup (``website/src/api/acpBackend.ts``) names each one."""
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_KNOWN, backend_to_stored

        source = (
            Path(__file__).resolve().parents[1] / "website" / "src" / "api" / "acpBackend.ts"
        ).read_text(encoding="utf-8")
        body = source[source.index("export function acpBackendName") :]
        body = body[: body.index("\n}\n")]
        named = {"kiro", "kas"} | {
            line.split("'")[1] for line in body.splitlines() if line.strip().startswith("case '")
        }
        assert {backend_to_stored(b) for b in ACP_BACKENDS_KNOWN} <= named

    def test_the_refusal_names_the_harness(self):
        from kiro_crew.crewmate_harness import CrewmateHarnessUnavailable

        assert "OpenAI Codex" in str(CrewmateHarnessUnavailable("atlas", "codex"))
        assert "an unknown harness" in str(CrewmateHarnessUnavailable("atlas", "nope"))

    def test_a_pin_that_stopped_being_startable_drops_the_model_without_raising(self):
        from kiro_crew.dashboard.session_control_parts.session_create import (
            _inherited_pin_foreign_to_child,
        )

        reason = _inherited_pin_foreign_to_child(
            "claude-opus-5", _cfg("codex"), "kas", validated_for_worker=False, crew="atlas"
        )
        assert reason is not None and "cannot start" in reason


class TestStoredPinDisplay:
    SECRET = "sk-test-not-a-real-secret-0000"

    def test_known_spellings_and_inherit_are_preserved(self):
        from kiro_crew.agent_sdk.backends import ACP_BACKENDS_KNOWN, backend_to_stored
        from kiro_crew.crewmate_harness import CrewBackendPin, display_stored_harness

        for stored in ["", *(backend_to_stored(b) for b in ACP_BACKENDS_KNOWN)]:
            assert display_stored_harness(stored) == stored
            assert CrewBackendPin("atlas", stored).display_stored == stored

    @pytest.mark.parametrize("stored", [SECRET, "no-such-harness", "CLAUDE", "claude\nsecret"])
    def test_unknown_text_is_never_displayed_or_logged(self, stored, caplog):
        import logging

        from kiro_crew.crewmate_harness import (
            CrewmateHarnessUnavailable,
            crewmate_stored_pin,
            harness_label,
        )

        pin = crewmate_stored_pin(_cfg(stored), DM_KEY)
        assert pin is not None and pin.stored == stored
        assert pin.display_stored == "unknown"
        assert harness_label(stored) == "an unknown harness"
        with caplog.at_level(logging.WARNING):
            try:
                pin.resolve()
            except CrewmateHarnessUnavailable as exc:
                assert exc.stored == stored
                assert stored not in str(exc) and stored not in repr(exc)
                assert "an unknown harness" in str(exc)
                logging.getLogger(__name__).exception("Refused pin %r: %s", pin, exc)
            else:
                pytest.fail("an unknown stored pin must still refuse")
        assert "crewmate_harness_unavailable" in caplog.text
        assert stored not in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("owner", [False, True])
    async def test_resolved_model_never_echoes_unknown_text(
        self, seeded, owner, monkeypatch, caplog
    ):
        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].acp_backend = self.SECRET
        cfg.save()
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
            lambda request: owner,
        )
        async with TestClient(TestServer(_app(), host="127.0.0.1")) as client:
            response = await client.get("/api/agents/resolved-model", params={"agent": seeded})
            assert response.status == 200
            text = await response.text()
            body = await response.json()
        assert self.SECRET not in text + caplog.text
        if owner:
            assert body["acp_backend"] == "unknown"
            assert body["harness"] == ""
            assert "an unknown harness" in body["harness_error"]
        else:
            assert "acp_backend" not in body
        assert KiroCrewConfig.load().agents[seeded].acp_backend == self.SECRET

    @pytest.mark.asyncio
    @pytest.mark.parametrize("field", ["model", "worker_model"])
    @pytest.mark.parametrize("locked", [False, True])
    async def test_crew_update_refusal_never_echoes_unknown_text(
        self, seeded, field, locked, monkeypatch, caplog
    ):
        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].acp_backend = self.SECRET
        cfg.save()
        if locked:

            async def no_probe(*args, **kwargs):
                return None

            monkeypatch.setattr(
                "kiro_crew.dashboard.handlers.agents._revalidate_crew_pin", no_probe
            )
        async with TestClient(TestServer(_app(), host="127.0.0.1")) as client:
            response = await client.put(f"/api/agents/{seeded}", json={field: "some-model"})
            assert response.status == (409 if locked else 400)
            text = await response.text()
            body = await response.json()
        assert "crewmate_harness_unavailable" in body["error"]
        assert "an unknown harness" in body["error"]
        assert self.SECRET not in text + caplog.text
        record = KiroCrewConfig.load().agents[seeded]
        assert record.acp_backend == self.SECRET and getattr(record, field) == ""


class TestCrewmateHarnesses:
    """The picker's one server-side list: selectable here AND crewmate-capable."""

    def test_only_selectable_and_crewmate_capable_harnesses_are_offered(self, monkeypatch):
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import crewmate_harnesses

        # opencode/goose dispatch but have no member-spec capture; strands neither.
        selectable = {"kas", "claude", "codex", "opencode", "goose", "strands"}
        monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset(selectable))
        assert crewmate_harnesses(_cfg()) == ["claude", "codex", "kas"]

    def test_a_harness_without_the_worker_kit_is_not_offered_nor_saved(self, monkeypatch):
        """RFC O6: deepseek runs a chat but not a Crew bot's workers, so no pick."""
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import crewmate_harnesses, harness_pin_rejected

        monkeypatch.setattr(
            backends, "selectable_backends", lambda: frozenset({"kas", "claude", "deepseek"})
        )
        assert crewmate_harnesses(_cfg()) == ["claude", "kas"]
        assert harness_pin_rejected("deepseek", _cfg()) is not None

    def test_pi_carries_the_worker_kit_so_it_is_offered_and_saved(self, monkeypatch):
        """RFC 5.4: pi's worker capture landed, so a Crew bot's chat and its workers
        run there and the picker offers it."""
        from kiro_crew import sandbox
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import crewmate_harnesses, harness_pin_rejected

        monkeypatch.setattr(
            backends, "selectable_backends", lambda: frozenset({"kas", "claude", "pi"})
        )
        # A host whose sandbox can confine pi, like the save test below.
        monkeypatch.setattr(sandbox, "credential_mask_applies", lambda _mode: True)
        assert crewmate_harnesses(_cfg()) == ["claude", "kas", "pi"]
        assert harness_pin_rejected("pi", _cfg()) is None

    def test_no_offered_harness_lands_on_kas(self):
        """The picker and the pin fallback read one rule: an offered pick runs where picked."""
        from kiro_crew.crewmate_harness import crewmate_harnesses, kas_pin_harnesses

        assert not set(crewmate_harnesses(_cfg())) & set(kas_pin_harnesses())

    def test_a_capable_harness_that_is_not_selectable_is_not_offered(self, monkeypatch):
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import crewmate_harnesses

        monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"kas"}))
        assert crewmate_harnesses(_cfg()) == ["kas"]

    def test_a_governance_lock_removes_the_harness(self, monkeypatch):
        """The ``agent_backend`` scope narrows ``selectable_backends()``; the list follows."""
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import crewmate_harnesses

        monkeypatch.setattr(
            backends, "selectable_backends", lambda: frozenset(backends._selectable)
        )
        try:
            backends.apply_selectable_denials({"claude", "codex"})
            offered = crewmate_harnesses(_cfg())
        finally:
            backends.apply_selectable_denials(set())
        assert "claude" not in offered and "codex" not in offered
        assert "kas" in offered

    def test_a_kiro_pin_is_never_offered(self):
        from kiro_crew.crewmate_harness import crewmate_harnesses

        # The Kiro CLI harness is removed: a Bot is pinned to KAS, never to "kiro".
        assert "kiro" not in crewmate_harnesses(_cfg())
        assert "kiro" not in crewmate_harnesses(_cfg(kas_bundle=True))
        assert "kas" in crewmate_harnesses(_cfg())

    def test_worker_limits_name_their_harnesses(self, monkeypatch):
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import worker_harnesses

        monkeypatch.setattr(
            backends, "selectable_backends", lambda: frozenset({"kas", "claude", "codex"})
        )
        assert worker_harnesses(_cfg()) == sorted(
            b for b in ("kas", "claude", "codex") if b in backends.ACP_BACKENDS_MATE_WORKER_KIT
        )

    def test_a_kas_boot_proved_unstartable_is_not_offered(self, monkeypatch):
        """LTS boot recorded KAS cannot start: neither the picker nor a save offers it."""
        from kiro_crew import lts_boot
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import (
            crewmate_harnesses,
            harness_pin_rejected,
            worker_harnesses,
        )

        monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"kas", "claude"}))
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        monkeypatch.setattr(lts_boot, "_kas_refusal", ("KAS failed", "fix it"))
        cfg = _cfg()
        assert crewmate_harnesses(cfg) == ["claude"]
        assert "must be one of" in (harness_pin_rejected("kas", cfg) or "")
        assert "kas" not in worker_harnesses(cfg) and "claude" in worker_harnesses(cfg)
        # Nothing recorded: KAS is offered again.
        monkeypatch.setattr(lts_boot, "_kas_refusal", None)
        assert "kas" in crewmate_harnesses(cfg)

    def test_a_kiro_pin_on_kas_has_kas_worker_limits(self):
        """A worker checks its runtime, so a Kiro CLI pin that starts on KAS has KAS's kit."""
        from kiro_crew.crewmate_harness import worker_harnesses

        assert "kiro" not in worker_harnesses(_cfg())
        assert "kas" in worker_harnesses(_cfg())

    def test_the_save_accepts_exactly_the_offered_list(self, monkeypatch):
        from kiro_crew import sandbox
        from kiro_crew.agent_sdk import backends
        from kiro_crew.crewmate_harness import crewmate_harnesses, harness_pin_rejected

        monkeypatch.setattr(
            backends, "selectable_backends", lambda: frozenset({"kas", "codex", "opencode"})
        )
        # A host whose sandbox can confine codex; the refusing host is the next test.
        monkeypatch.setattr(sandbox, "credential_mask_applies", lambda _mode: True)
        cfg = _cfg()
        for stored in crewmate_harnesses(cfg):
            assert harness_pin_rejected(stored, cfg) is None
        assert harness_pin_rejected("", cfg) is None
        for refused in ("kiro", "opencode", "claude"):
            assert "must be one of" in (harness_pin_rejected(refused, cfg) or "")

    def test_a_harness_the_launch_refuses_on_this_host_is_not_saved(self, monkeypatch):
        """A pin every session start refuses here is refused with that sentence."""
        from kiro_crew import sandbox
        from kiro_crew.agent_sdk import backends
        from kiro_crew.agent_sdk.tool_gate import sandbox_floor_refusal
        from kiro_crew.crewmate_harness import harness_pin_rejected

        monkeypatch.setattr(backends, "selectable_backends", lambda: frozenset({"kas", "codex"}))
        monkeypatch.setattr(sandbox, "credential_mask_applies", lambda _mode: False)
        cfg = _cfg()
        assert harness_pin_rejected("codex", cfg) == sandbox_floor_refusal("codex", "auto")
        assert harness_pin_rejected("kas", cfg) is None


class TestSaveRefusesAnUncapableHarness:
    @pytest.mark.parametrize("bad", ["kiro", "opencode"])
    @pytest.mark.asyncio
    async def test_a_selectable_but_uncapable_harness_is_refused(self, seeded, bad, monkeypatch):
        from kiro_crew.agent_sdk import backends

        monkeypatch.setattr(
            backends, "selectable_backends", lambda: frozenset({"kas", "claude", "opencode"})
        )
        async with TestClient(TestServer(_app())) as client:
            resp = await client.put(f"/api/agents/{seeded}", json={"acp_backend": bad})
            assert resp.status == 400
            assert (await resp.json())["code"] == "invalid_acp_backend"
        assert KiroCrewConfig.load().agents[seeded].acp_backend == ""

    @pytest.mark.asyncio
    async def test_a_hand_edited_uncapable_pin_stays_named_in_the_readout(self, seeded):
        """Not offered, and not hidden: the stored value is still read back."""
        cfg = KiroCrewConfig.load()
        cfg.agents[seeded].acp_backend = "kiro"
        cfg.save()
        async with TestClient(TestServer(_app())) as client:
            body = await (
                await client.get("/api/agents/resolved-model", params={"agent": seeded})
            ).json()
        assert body["acp_backend"] == "kiro"
        assert "kiro" not in body["harnesses"]
