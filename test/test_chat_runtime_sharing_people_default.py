"""Who shares one engine process when nobody touched the setting.

``agent.chat_runtime_sharing_isolate_people`` unset follows Shared Crew: off on a
gateway one person drives (one pool, as before), on while Shared Crew is on
(``shared_crew.preview.preview_enabled``), so two people never share a process.
A value the operator wrote wins either way. An app's sessions pool per app and
never join a person's pool.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider

from kiro_crew.acp import chat_runtime_sharing as sharing
from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.acp_backends import ACP_BACKEND_KAS
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.providers import chat_share
from kiro_crew.providers import chat_share_fabric as chat_share_fabric
from kiro_crew.shared_crew import preview
from kiro_crew.shared_crew.contracts import Principal, PrincipalKind, Provenance

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ALICE = "p_alice"
BOB = "p_bob"
#: A conductor and two of its workers, and an unrelated chat, all one person's.
ONE_PERSON = ["chat-1-1790000000", "chat-2-1790000000", "chat-3-1790000000", "chat-9-1"]


def _person(pid: str) -> Principal:
    return Principal(id=pid, kind=PrincipalKind.HUMAN, provenance=Provenance.LOCAL_OPERATOR)


def _cfg(isolate=None, **agent):
    if isolate is not None:
        agent["chat_runtime_sharing_isolate_people"] = isolate
    return SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={}),
        agent=SimpleNamespace(chat_runtime_sharing_max_sessions=64, **agent),
    )


@pytest.fixture
def gateway(monkeypatch):
    """``gateway(shared_crew=..., isolate=...)``: the live config and the Shared Crew gate."""
    monkeypatch.delenv(preview.PREVIEW_ENV, raising=False)
    monkeypatch.setattr(preview, "_boot_stored", False)

    def set_(*, shared_crew: bool, isolate=None) -> None:
        if shared_crew:
            monkeypatch.setenv(preview.PREVIEW_ENV, "1")
        else:
            monkeypatch.delenv(preview.PREVIEW_ENV, raising=False)
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: _cfg(isolate))

    return set_


@pytest.fixture
def people():
    creators: dict[str, Principal] = {}
    sharing_fabric.set_share_principal_reader(lambda key: creators.get(key, Principal.unknown()))
    yield creators
    sharing_fabric.set_share_principal_reader(None)


# -- the setting --------------------------------------------------------------


def test_the_setting_ships_unset():
    assert KiroCrewConfig().agent.chat_runtime_sharing_isolate_people is None


@pytest.mark.parametrize("stored, want", [(True, True), (False, False), ("true", None), (1, None)])
def test_the_loader_keeps_only_a_bool_the_operator_wrote(stored, want):
    from config_loader_helpers import _load_from_dict

    cfg = _load_from_dict({"agent": {"chat_runtime_sharing_isolate_people": stored}})
    assert cfg.agent.chat_runtime_sharing_isolate_people is want


@pytest.mark.parametrize(
    "shared_crew, isolate, want",
    [
        (False, None, False),  # a single-user gateway: one pool, as before
        (True, None, True),  # Shared Crew on: one person per process
        (True, False, False),  # the operator chose the pool on a Shared Crew
        (False, True, True),  # the operator chose isolation on a single-user gateway
    ],
)
def test_isolation_follows_shared_crew_unless_the_operator_chose(
    gateway, shared_crew, isolate, want
):
    gateway(shared_crew=shared_crew, isolate=isolate)
    assert sharing_fabric.isolates_people() is want


def test_an_unreadable_shared_crew_gate_isolates(gateway, monkeypatch):
    gateway(shared_crew=False)

    def boom():
        raise OSError("unreadable")

    monkeypatch.setattr(preview, "preview_enabled", boom)
    assert sharing_fabric.isolates_people() is True


def test_an_unreadable_shared_crew_gate_is_logged_once_as_a_warning(gateway, monkeypatch, caplog):
    gateway(shared_crew=False)

    def boom():
        raise OSError("unreadable")

    monkeypatch.setattr(preview, "preview_enabled", boom)
    with caplog.at_level("WARNING", logger=sharing.logger.name):
        assert sharing_fabric.isolates_people() is True
        assert sharing_fabric.isolates_people() is True
    said = [r for r in caplog.records if "Shared Crew switch could not be read" in r.message]
    assert len(said) == 1 and said[0].levelname == "WARNING"
    assert "people are isolated" in said[0].message


# -- who shares -----------------------------------------------------------------


def test_two_people_never_share_by_default_on_a_shared_crew(gateway, people):
    gateway(shared_crew=True)
    people["dashboard:chat-a"] = _person(ALICE)
    people["dashboard:chat-b"] = _person(BOB)
    alice = sharing_fabric.share_principal_of("dashboard:chat-a")
    bob = sharing_fabric.share_principal_of("dashboard:chat-b")
    assert alice == ALICE and bob == BOB
    assert sharing_fabric.POOL_PRINCIPAL not in (alice, bob)


def test_a_session_with_no_confirmed_person_shares_with_nobody_on_a_shared_crew(gateway, people):
    gateway(shared_crew=True)
    assert sharing_fabric.share_principal_of("dashboard:chat-u") == "dashboard:chat-u"


def test_the_operator_s_false_pools_two_people_on_a_shared_crew(gateway, people):
    gateway(shared_crew=True, isolate=False)
    people["dashboard:chat-a"] = _person(ALICE)
    people["dashboard:chat-b"] = _person(BOB)
    assert {
        sharing_fabric.share_principal_of("dashboard:chat-a"),
        sharing_fabric.share_principal_of("dashboard:chat-b"),
    } == {sharing_fabric.POOL_PRINCIPAL}


def test_one_person_s_conductor_and_workers_share_on_a_shared_crew(gateway, people):
    gateway(shared_crew=True)
    for key in ONE_PERSON:
        people[f"dashboard:{key}"] = _person(ALICE)
    assert {sharing_fabric.share_principal_of(f"dashboard:{k}") for k in ONE_PERSON} == {ALICE}


def test_a_conductor_s_worker_lands_in_its_conductor_s_person_on_a_shared_crew(gateway):
    """The worker's slot takes its conductor's live creator (``inherit_live_creator``)."""
    from kiro_crew.dashboard.state_parts.dashboard_state import _share_principal
    from kiro_crew.shared_crew.attribution import inherit_live_creator, stamp_creator
    from kiro_crew.shared_crew.contracts import ActorContext, Transport

    def slot(key):
        return SimpleNamespace(key=key, _created_by="", _origin="", _attribution=None)

    conductor, worker, bobs = slot("chat-2-1"), slot("chat-3-1"), slot("chat-7-1")
    for s, who in ((conductor, ALICE), (bobs, BOB)):
        stamp_creator(
            s, ActorContext(principal=_person(who), request_id="r", transport=Transport.HTTP)
        )
    inherit_live_creator(worker, conductor)
    state = SimpleNamespace(_slots={s.key: s for s in (conductor, worker, bobs)})
    gateway(shared_crew=True)
    sharing_fabric.set_share_principal_reader(lambda key: _share_principal(state, key))
    try:
        got = sharing_fabric.share_principal_of("dashboard:chat-3-1")
        assert got == sharing_fabric.share_principal_of("dashboard:chat-2-1") == ALICE
        assert got not in (
            "dashboard:chat-3-1",
            sharing_fabric.share_principal_of("dashboard:chat-7-1"),
        )
    finally:
        sharing_fabric.set_share_principal_reader(None)


def test_a_single_user_gateway_keeps_its_one_pool(gateway, people):
    """Byte for byte as before: every key, person or not, answers the pool."""
    gateway(shared_crew=False)
    people["dashboard:chat-a"] = _person(ALICE)
    keys = [f"dashboard:{k}" for k in ONE_PERSON] + [
        "dashboard:chat-a",
        "dashboard:chat-u",
        "cron:job1",
        "wf-pool:wf_000002:3",
        "wf:wf_000002:7",
    ]
    assert {sharing_fabric.share_principal_of(k) for k in keys} == {sharing_fabric.POOL_PRINCIPAL}
    assert sharing_fabric.trust_scope_for(
        ACP_BACKEND_KAS, sharing_fabric.POOL_PRINCIPAL, ("m", "s")
    ) == (
        "pool",
        "",
        "",
    )


def _reason(key: str) -> str:
    return sharing_fabric.chat_sharing_ineligible_reason(
        session_key=key,
        memory_mode="persistent",
        sharing_enabled=True,
        backend=ACP_BACKEND_KAS,
        member_context=False,
        kas_engine_ready=True,
        member_scope_known=True,
        harness_enabled=True,
    )


@pytest.mark.parametrize("key", ["wf-pool:wf_000002:3", "wf:wf_000002:7", "wf-unpooled:wf_1:0"])
def test_a_workflow_step_shares_on_one_user_and_keeps_its_own_on_a_shared_crew(gateway, key):
    gateway(shared_crew=False)
    assert _reason(key) == ""
    gateway(shared_crew=True)
    assert _reason(key) == "origin_not_dashboard"


def test_a_sub_agent_is_never_placed_here(gateway):
    """A sub-agent rides its parent's process (session sharing), never this pool."""
    for shared_crew in (False, True):
        gateway(shared_crew=shared_crew)
        assert _reason("subagent:chat-1-1790000000:abc") == "origin_not_dashboard"


def test_an_lts_build_shares_nothing_whatever_is_stored(monkeypatch):
    monkeypatch.setattr("kiro_crew.edition_locks.local_enable_locked", lambda name: True)
    assert sharing.chat_runtime_sharing_enabled(_cfg(False)) is False


# -- apps -------------------------------------------------------------------------


def test_an_app_pools_per_app_and_never_in_the_person_s_pool(gateway, people):
    gateway(shared_crew=False)
    meetings = sharing_fabric.share_principal_of("meetings-abc", owning_app="meetings")
    again = sharing_fabric.share_principal_of("meetings-def", owning_app="meetings")
    radar = sharing_fabric.share_principal_of("radar-abc", owning_app="radar")
    assert meetings == again != sharing_fabric.POOL_PRINCIPAL
    assert radar != meetings
    assert (
        sharing_fabric.share_principal_of("dashboard:chat-a", owning_app="")
        == sharing_fabric.POOL_PRINCIPAL
    )


def test_on_a_shared_crew_an_app_splits_its_person_and_an_unknown_stays_alone(gateway, people):
    gateway(shared_crew=True)
    people["dashboard:chat-a"] = _person(ALICE)
    slot = sharing_fabric.share_principal_of("dashboard:chat-a", owning_app="meetings")
    assert slot not in (ALICE, sharing_fabric.POOL_PRINCIPAL) and slot.startswith(ALICE)
    assert (
        sharing_fabric.share_principal_of("meetings-abc", owning_app="meetings") == "meetings-abc"
    )
    assert _reason("meetings-abc") == "origin_not_dashboard"


class _AppProvider(_PlacementProvider):
    def __init__(self, key: str, app: str) -> None:
        super().__init__(backend=ACP_BACKEND_KAS)
        self._key = key
        self.owning_app = app

    def _owning_session_key(self) -> str:
        return self._key


def _resolve(provider):
    sharing_cfg = SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={}),
        agent=SimpleNamespace(chat_runtime_sharing_max_sessions=64),
    )

    async def scenario():
        with (
            patch("kiro_crew.config.live.snapshot", return_value=sharing_cfg),
            patch.object(chat_share_fabric, "kas_chat_sharing_ready", return_value=True),
            patch.object(chat_share_fabric, "agent_spawns_native_subagents", return_value=False),
            patch.object(chat_share_fabric, "member_scope_of", return_value=("", "")),
        ):
            return await chat_share_fabric.resolve_chat_share(
                provider,
                work_dir="/w",
                agent="kirocrew-worker",
                sandbox_mode="auto",
                extra_env={},
                mcp_gateway_overlay=None,
                mcp_gateway_socket=None,
                configured_model="",
                launch_agent="",
                remote_workspace=False,
            )

    return asyncio.run(scenario())


def test_the_placement_keys_an_app_turn_apart_from_the_person_s_chat(gateway):
    gateway(shared_crew=False)
    chat = _resolve(_AppProvider("dashboard:chat-1-1790000000", ""))
    app = _resolve(_AppProvider("meetings-abc", "meetings"))
    assert chat is not None and app is not None
    assert chat.key.trust_scope[0] == sharing_fabric.POOL_PRINCIPAL
    assert app.key.trust_scope[0] != sharing_fabric.POOL_PRINCIPAL
    assert chat.key != app.key


def test_owning_app_is_written_only_by_session_allocation():
    """The key's app comes from ``AcpProvider.owning_app``, and nothing but session
    allocation (from its caller's app) writes it: no transcript or request-body reader.
    """
    import ast
    from pathlib import Path

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    writers = set()
    for path in root.rglob("*.py"):
        if "tests" in path.relative_to(root).parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            targets = getattr(node, "targets", None) or [getattr(node, "target", None)]
            for target in targets:
                if isinstance(target, ast.Attribute) and target.attr == "owning_app":
                    writers.add(path.relative_to(root).as_posix())
    assert writers == {
        "providers/acp.py",  # the "" default in __init__
        "session_allocation_parts/get_or_create.py",  # the caller's app, two starts
        # A built-in app naming itself with a literal.
        "apps/builtins/auto_improvement/spine/agent_runner.py",
    }
