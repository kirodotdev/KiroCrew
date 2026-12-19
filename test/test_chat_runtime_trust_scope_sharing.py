"""Chat runtime sharing inside one trust scope: one person (and, off KAS, one Bot).

Each rule below has a test that reddens without it:

* On KAS a lead, a conductor and workers with different agents, specs, models and
  efforts land on ONE process: KAS takes all of those per session.
* Two people never share, whatever else matches: the person is in the key's trust
  scope. The same person's sessions share across session trees.
* A session whose person cannot be read is a scope of its own.
* A scope past the cap spills to a second process of the SAME scope.
* On KAS one person's Bots and memory stores share a process; on a harness that
  confirms member projections per process (claude, codex), two Bots' keys never
  match. A Bot session whose member record cannot be read is refused.
* With the preview off nothing is read and nothing is placed.
"""

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider, confirming, make_placement
from sharing_isolated import _people_isolated  # noqa: F401

from kiro_crew import runtime_ownership as ro
from kiro_crew.acp import chat_runtime_sharing as sharing
from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.acp.chat_runtime_sharing_fabric import ChatRuntimeKey, share_principal_of
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
)
from kiro_crew.providers import chat_share, chat_share_fabric
from kiro_crew.providers.chat_share_fabric import resolve_chat_share
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

LEAD = "chat-1-1790000000"
CONDUCTOR = "chat-2-1790000000"
WORKER_A = "chat-3-1790000000"
WORKER_B = "chat-4-1790000000"
OTHER_LEAD = "chat-9-1790000000"
#: Two people. ``LEAD``'s tree and ``OTHER_LEAD``'s are both ``ALICE``'s unless a
#: test says otherwise.
ALICE = "p_alice"
BOB = "p_bob"


def _person(pid: str):
    """One known person: a human the server established as the local operator."""
    from kiro_crew.shared_crew.contracts import Principal, PrincipalKind, Provenance

    return Principal(id=pid, kind=PrincipalKind.HUMAN, provenance=Provenance.LOCAL_OPERATOR)


class _Runtime:
    def __init__(self, pid: int) -> None:
        self.pid = pid

    def is_alive(self) -> bool:
        return True


def _spawner():
    made: list[_Runtime] = []

    async def spawn() -> _Runtime:
        rt = _Runtime(9000 + len(made))
        made.append(rt)
        return rt

    return spawn, made


def _kas_placement(session_key: str, principal: str, **overrides):
    """A KAS placement of *principal*'s *session_key*, confirmed as read."""
    args = dict(session_key=session_key, principal=principal)
    args.update(overrides)
    p = make_placement(provider=_PlacementProvider(backend=ACP_BACKEND_KAS), **args)
    p._read_confirmation = confirming(
        (p._spec_generation, "acct-A", "auto", False, p._kas_telemetry)
    )
    return p


def _place_all(
    placements,
    cap: int = 10,
    native=lambda w, a, b="": False,
    pins=lambda w, a, t: False,
) -> list[_Runtime]:
    spawn, made = _spawner()

    async def scenario():
        # One table for main's inherited methods and the fabric's own.
        fresh = chat_share.RUNTIME_OWNERSHIP = FabricRuntimeOwnership()
        on_table = patch("kiro_crew.runtime_ownership.table", return_value=fresh)
        on_table.start()
        try:
            with (
                patch.object(chat_share_fabric, "agent_spawns_native_subagents", native),
                patch.object(chat_share_fabric, "agent_pins_tool_surface", pins),
            ):
                return [await p.place(spawn) for p in placements]
        finally:
            chat_share.RUNTIME_OWNERSHIP = ro.RUNTIME_OWNERSHIP
            on_table.stop()

    for p in placements:
        p.cap = cap
    placed = asyncio.run(scenario())
    assert len({id(rt) for rt in placed}) == len(made)
    return placed


# -- one person, one KAS process ---------------------------------------------------


def test_a_lead_conductor_and_workers_with_different_agents_land_on_one_kas_process():
    tree = [
        _kas_placement(
            LEAD,
            ALICE,
            agent="kirocrew-team-lead",
            configured_model="claude-opus-5.5",
            spec_generation="lead-spec",
        ),
        _kas_placement(
            CONDUCTOR, ALICE, agent="kirocrew-conductor", configured_model="", spec_generation="c"
        ),
        _kas_placement(
            WORKER_A,
            ALICE,
            agent="kirocrew-worker",
            configured_model="claude-opus-5",
            spec_generation="w",
        ),
        _kas_placement(
            WORKER_B,
            ALICE,
            agent="kirocrew-worker",
            configured_model="claude-sonnet",
            spec_generation="w2",
        ),
    ]
    placed = _place_all(tree)
    assert len({rt.pid for rt in placed}) == 1
    assert [p.joined for p in tree] == [False, True, True, True]
    assert tree[-1].leases_on_runtime == 4


def test_an_agent_without_a_tool_search_loader_never_joins_another_agents_process():
    # Tool Search is decided per process from the founder's spec; a joiner whose spec
    # grants no loader would be refused at session/new on a process that defers.
    lead = _kas_placement(LEAD, ALICE, agent="kirocrew-team-lead", spec_generation="lead")
    bare = _kas_placement(
        WORKER_A, ALICE, agent="no-loader", spec_generation="nl", tool_surface_pinned=True
    )
    bare_twin = _kas_placement(
        WORKER_B, ALICE, agent="no-loader", spec_generation="nl", tool_surface_pinned=True
    )
    placed = _place_all([lead, bare, bare_twin])
    assert placed[0].pid != placed[1].pid
    assert placed[1].pid == placed[2].pid
    assert bare.key.agent == "no-loader" and bare.key.spec_generation == "nl"


def _tool_search(enabled: bool):
    return SimpleNamespace(enabled=enabled)


def test_a_spec_that_gains_native_subagents_during_placement_takes_its_own_process():
    # Admission is read before placement and the KAS key carries no spec, so the
    # grant is read again once the process is in hand.
    lead = _kas_placement(LEAD, ALICE, agent="kirocrew-team-lead")
    worker = _kas_placement(WORKER_A, ALICE, agent="kirocrew-worker")
    placed = _place_all([lead, worker], native=lambda w, a, b="": a == "kirocrew-worker")
    assert placed[0].pid != placed[1].pid
    assert worker.joinable is False and lead.joined is False and worker.joined is False


def test_a_spec_that_loses_its_loader_during_placement_takes_its_own_process():
    # The key was built while the worker's spec granted the loader; the grant is
    # read again once the process is in hand.
    lead = _kas_placement(LEAD, ALICE, agent="kirocrew-team-lead")
    worker = _kas_placement(WORKER_A, ALICE, agent="kirocrew-worker")
    placed = _place_all([lead, worker], pins=lambda w, a, t: a == "kirocrew-worker")
    assert placed[0].pid != placed[1].pid
    assert worker.joinable is False and worker.joined is False


@pytest.mark.parametrize(
    "spec, tool_search, pinned",
    [
        ({"tools": ["*"]}, _tool_search(True), False),
        # A spec that mounts nothing switches MCP off for the whole process.
        ({"tools": [], "includeMcpJson": False}, None, True),
        ({"tools": [], "includeMcpJson": False}, _tool_search(True), True),
        ({"tools": ["@kirocrew-core"]}, _tool_search(True), True),
        # Settings sent with Tool Search off still carry the founder's neverDefer.
        ({"tools": ["@kirocrew-core"]}, _tool_search(False), True),
        ({"tools": ["@kirocrew-core"]}, None, False),
    ],
)
def test_only_a_loader_free_agent_under_tool_search_pins_its_process(spec, tool_search, pinned):
    with (
        patch("kiro_crew.agent.ensure_agent_materialized"),
        patch("kiro_crew.acp.harness.kas.resolve_projected_spec", return_value=(spec, None)),
    ):
        assert sharing.agent_pins_tool_surface("/w", "a", tool_search) is pinned


def test_an_edit_to_a_crewmate_folder_spec_changes_the_spec_generation(tmp_path, monkeypatch):
    # KAS resolves the Bot service agents from the crewmate folder, so a pinned
    # key must see an edit there.
    from kiro_crew.config import paths

    mates, user = tmp_path / "mates", tmp_path / "user"
    mates.mkdir()
    user.mkdir()
    spec = mates / "kirocrew-mate-worker.json"
    spec.write_text('{"name": "kirocrew-mate-worker", "tools": []}')
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr("kiro_crew.agent.kiro_agents_dir_path", lambda: user)
    before = sharing.agent_spec_generation(None, "kirocrew-mate-worker")
    spec.write_text('{"name": "kirocrew-mate-worker", "tools": ["@kirocrew-core"]}')
    assert sharing.agent_spec_generation(None, "kirocrew-mate-worker") != before


def test_a_bot_service_agent_in_the_crewmate_folder_is_admitted_on_kas(tmp_path, monkeypatch):
    # The Bot conductor and worker specs live only in the crewmate folder; the
    # kiro-cli lookup (project, then user) misses them and refuses every Bot tree.
    from kiro_crew.config import paths

    mates, user = tmp_path / "mates", tmp_path / "user"
    mates.mkdir()
    user.mkdir()
    (mates / "kirocrew-mate-worker.json").write_text(
        '{"name": "kirocrew-mate-worker", "tools": ["@kirocrew-core"]}'
    )
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(paths, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr("kiro_crew.agent.kiro_agents_dir_path", lambda: user)
    assert (
        sharing.agent_spawns_native_subagents(None, "kirocrew-mate-worker", ACP_BACKEND_KAS)
        is False
    )


def test_an_unreadable_kas_spec_still_refuses_native_subagent_admission():
    with patch("kiro_crew.acp.harness.kas.resolve_projected_spec", side_effect=OSError("x")):
        assert sharing.agent_spawns_native_subagents(None, "kirocrew-worker", ACP_BACKEND_KAS)


def test_an_unreadable_spec_pins_its_process():
    with (
        patch("kiro_crew.agent.ensure_agent_materialized"),
        patch("kiro_crew.acp.harness.kas.resolve_projected_spec", side_effect=OSError("x")),
    ):
        assert sharing.agent_pins_tool_surface("/w", "a", _tool_search(True)) is True


@pytest.mark.parametrize("field", sorted(sharing_fabric.KAS_PER_SESSION_FIELDS))
def test_kas_leaves_each_per_session_field_out_of_the_key(field):
    base = dict(
        work_dir="/w",
        agent="a",
        sandbox_mode="auto",
        extra_env={},
        acp_backend=ACP_BACKEND_KAS,
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        trust_scope=(ALICE, "", ""),
    )
    other = {field: "something-else"}
    assert ChatRuntimeKey.build(**base) == ChatRuntimeKey.build(**{**base, **other})
    # kiro-cli reads them once at startup, so a kiro key still splits on each.
    kiro = {**base, "acp_backend": ACP_BACKEND_KIRO}
    assert ChatRuntimeKey.build(**kiro) != ChatRuntimeKey.build(**{**kiro, **other})


def test_only_listed_harnesses_take_fields_per_session():
    """The one table a harness joins tree sharing through: KAS and claude."""
    assert set(sharing_fabric.PER_SESSION_FIELDS_BY_BACKEND) == {
        ACP_BACKEND_KAS,
        ACP_BACKEND_CLAUDE,
    }
    assert (
        sharing_fabric.per_session_fields(ACP_BACKEND_KAS) == sharing_fabric.KAS_PER_SESSION_FIELDS
    )
    assert (
        sharing_fabric.per_session_fields(ACP_BACKEND_CLAUDE) == sharing.CLAUDE_PER_SESSION_FIELDS
    )
    assert sharing_fabric.per_session_fields(ACP_BACKEND_KIRO) == frozenset()


@pytest.mark.parametrize("field", sorted(sharing.CLAUDE_PER_SESSION_FIELDS))
def test_claude_leaves_each_per_session_field_out_of_the_key(field):
    base = dict(
        work_dir="/w",
        agent="a",
        sandbox_mode="auto",
        extra_env={},
        acp_backend=ACP_BACKEND_CLAUDE,
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        trust_scope=(ALICE, "", ""),
    )
    assert ChatRuntimeKey.build(**base) == ChatRuntimeKey.build(**{**base, field: "else"})
    # The scope and the process inputs still split it.
    assert ChatRuntimeKey.build(**base) != ChatRuntimeKey.build(
        **{**base, "trust_scope": ("x", "", "")}
    )
    assert ChatRuntimeKey.build(**base) != ChatRuntimeKey.build(**{**base, "work_dir": "/v"})


def test_only_a_founder_decided_tool_surface_keys_the_spec():
    """claude takes each session's MCP array in its own session/new, so no spec of its
    sessions pins the process; KAS decides it once at initialize."""
    assert sharing.keys_tool_surface(ACP_BACKEND_KAS) is True
    assert sharing.keys_tool_surface(ACP_BACKEND_CLAUDE) is False
    assert sharing.keys_tool_surface(ACP_BACKEND_KIRO) is False


def _claude_placement(session_key: str, principal: str, **overrides):
    """A claude placement of *principal*'s *session_key*, confirmed as read."""
    args = dict(session_key=session_key, principal=principal)
    args.update(overrides)
    p = make_placement(provider=_PlacementProvider(backend=ACP_BACKEND_CLAUDE), **args)
    p._read_confirmation = confirming(
        (p._spec_generation, "acct-A", "auto", False, p._kas_telemetry)
    )
    return p


def test_a_claude_lead_and_workers_with_different_agents_land_on_one_process():
    """A tool-surface reader that would pin every spec is never asked on claude."""
    tree = [
        _claude_placement(
            LEAD, ALICE, agent="kirocrew-team-lead", configured_model="model-a", spec_generation="l"
        ),
        _claude_placement(
            WORKER_A,
            ALICE,
            agent="kirocrew-worker",
            configured_model="model-b",
            spec_generation="w",
        ),
        _claude_placement(
            WORKER_B, ALICE, agent="kirocrew-worker", configured_model="", spec_generation="w2"
        ),
    ]
    placed = _place_all(tree, pins=lambda w, a, t: True)
    assert len({rt.pid for rt in placed}) == 1
    assert [p.joined for p in tree] == [False, True, True]


def test_two_peoples_claude_chats_never_share():
    lead = _claude_placement(LEAD, ALICE, agent="kirocrew-team-lead")
    other = _claude_placement("dashboard:other-root", BOB, agent="kirocrew")
    placed = _place_all([lead, other])
    assert placed[0].pid != placed[1].pid


def test_kas_shares_across_work_directories_off_macos():
    """Each KAS session sends its own folder as its cwd, so one person's sessions in
    two folders share a process; macOS binds a delegated runtime to one folder."""
    tree = [
        _kas_placement(LEAD, ALICE, work_dir="/w/one"),
        _kas_placement(WORKER_A, ALICE, work_dir="/w/two"),
    ]
    expected = 2 if sys.platform == "darwin" else 1
    assert len({rt.pid for rt in _place_all(tree)}) == expected


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS keys the folder itself")
def test_a_folder_with_sealed_project_mcp_files_keeps_its_own_process(tmp_path):
    """The spawn seals its folder's project MCP files read-only, once: a folder that
    holds one shares only with folders holding the same sealed files."""
    plain, project = tmp_path / "plain", tmp_path / "project"
    (project / ".kiro" / "settings").mkdir(parents=True)
    (project / ".kiro" / "settings" / "mcp.json").write_text("{}", encoding="utf-8")
    plain.mkdir()
    assert sharing_fabric.project_seal_of(plain) == ()
    seal = sharing_fabric.project_seal_of(project)
    assert seal and all(s.endswith("mcp.json") for s in seal)
    base = dict(
        agent="a",
        sandbox_mode="auto",
        extra_env={},
        acp_backend=ACP_BACKEND_KAS,
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        trust_scope=(ALICE, "", ""),
    )
    key = ChatRuntimeKey.build
    assert key(**base, work_dir=plain) == key(**base, work_dir=tmp_path / "other")
    assert key(**base, work_dir=plain) != key(**base, work_dir=project, project_seal=seal)
    # kiro-cli keys the folder, so it never reads the seal.
    kiro = {**base, "acp_backend": ACP_BACKEND_KIRO}
    assert key(**kiro, work_dir=plain).project_seal == ()


# -- people never share ----------------------------------------------------------


def test_two_people_never_share_a_process():
    placed = _place_all(
        [
            _kas_placement(LEAD, ALICE),
            _kas_placement(WORKER_A, ALICE),
            _kas_placement(OTHER_LEAD, BOB),
            _kas_placement(WORKER_B, BOB),
        ]
    )
    assert placed[0] is placed[1]
    assert placed[2] is placed[3]
    assert placed[0] is not placed[2]


def test_a_scope_past_the_cap_spills_to_a_second_process_of_the_same_scope():
    placed = _place_all(
        [
            _kas_placement(LEAD, ALICE),
            _kas_placement(CONDUCTOR, ALICE),
            _kas_placement(WORKER_A, ALICE),
            _kas_placement(OTHER_LEAD, BOB),
            _kas_placement(WORKER_B, ALICE),
        ],
        cap=2,
    )
    alice = {placed[0].pid, placed[1].pid, placed[2].pid, placed[4].pid}
    assert placed[0] is placed[1]
    assert placed[2] is placed[4]  # the spill process takes the scope's next session
    assert len(alice) == 2
    # Bob never lands on Alice's spill process, though it had room.
    assert placed[3].pid not in alice


def test_a_placement_that_gave_up_takes_a_process_nothing_else_matches():
    """A KAS key leaves the spec out, so the give-up must also make the scope unique."""
    spawn, made = _spawner()
    first = _kas_placement(LEAD, ALICE)
    moving = _kas_placement(WORKER_A, ALICE)
    moving._read_confirmation = confirming(
        *[("", f"acct-{n}", "auto", False, True) for n in range(2, 9)]
    )

    async def scenario():
        fresh = chat_share.RUNTIME_OWNERSHIP = FabricRuntimeOwnership()
        on_table = patch("kiro_crew.runtime_ownership.table", return_value=fresh)
        on_table.start()
        try:
            a = await first.place(spawn)
            b = await moving.place(spawn)
            return a, b
        finally:
            chat_share.RUNTIME_OWNERSHIP = ro.RUNTIME_OWNERSHIP
            on_table.stop()

    a, b = asyncio.run(scenario())
    assert a is not b
    assert moving.joinable is False
    assert moving.key.trust_scope[0].startswith("unsettled-")


# -- the person -----------------------------------------------------------------


def test_the_same_person_shares_across_session_trees():
    """Two trees of one person land on one process: the tree is not the scope."""
    placed = _place_all([_kas_placement(LEAD, ALICE), _kas_placement(OTHER_LEAD, ALICE)])
    assert placed[0] is placed[1]


def _creator_slot(key: str, creator: str | None) -> SimpleNamespace:
    """A slot whose creator THIS process stamped from a request, or none."""
    from kiro_crew.shared_crew.attribution import stamp_creator
    from kiro_crew.shared_crew.contracts import ActorContext, Transport

    slot = SimpleNamespace(key=key, _created_by="", _origin="", _attribution=None)
    if creator is not None:
        actor = ActorContext(principal=_person(creator), request_id="r", transport=Transport.HTTP)
        stamp_creator(slot, actor)
    return slot


def test_the_gateway_reader_names_the_slot_creator_from_a_prefixed_session_key():
    # The provider hands ``dashboard:<slot>`` while slots are keyed by slot name: an
    # unfolded lookup misses every row and each chat becomes a scope of its own.
    from kiro_crew.dashboard.chat_share_readers import _share_principal

    state = SimpleNamespace(
        _slots={LEAD: _creator_slot(LEAD, ALICE), WORKER_A: _creator_slot(WORKER_A, BOB)}
    )
    sharing_fabric.set_share_principal_reader(lambda key: _share_principal(state, key))
    try:
        assert share_principal_of(f"dashboard:{LEAD}") == ALICE
        assert share_principal_of(f"dashboard:{WORKER_A}") == BOB
        # A slot nobody stamped has no person: it shares with nobody.
        state._slots[WORKER_B] = _creator_slot(WORKER_B, None)
        assert share_principal_of(f"dashboard:{WORKER_B}") == f"dashboard:{WORKER_B}"
    finally:
        sharing_fabric.set_share_principal_reader(None)


def test_the_admitted_bucket_splits_a_scope_but_never_joins_two_people():
    """Admission binds a session to a BUDGET key: every unattributed caller shares
    one (``p_unknown``), every unattended run another. Two people's sessions bound to
    one bucket keep two scopes; one person's sessions in two slices keep two."""
    creators = {"dashboard:chat-alice": _person(ALICE), "dashboard:chat-bob": _person(BOB)}
    sharing_fabric.set_share_principal_reader(lambda key: creators[key])
    try:
        with patch(
            "kiro_crew.shared_crew.admission_gate.scope_principal_for_session",
            return_value="p_unknown",
        ):
            alice = share_principal_of("dashboard:chat-alice")
            bob = share_principal_of("dashboard:chat-bob")
        assert alice != bob
        with patch(
            "kiro_crew.shared_crew.admission_gate.scope_principal_for_session",
            side_effect=lambda key: {"dashboard:chat-alice": "s1"}.get(key, "s2"),
        ):
            one = share_principal_of("dashboard:chat-alice")
        assert one != alice
        # Admission off: the creator alone.
        assert share_principal_of("dashboard:chat-alice") == ALICE
    finally:
        sharing_fabric.set_share_principal_reader(None)


def test_an_admitted_session_whose_creator_is_unreadable_shares_with_nobody():
    sharing_fabric.set_share_principal_reader(lambda key: "")
    try:
        with patch(
            "kiro_crew.shared_crew.admission_gate.scope_principal_for_session",
            return_value="automation",
        ):
            assert share_principal_of("cron:jobA") == "cron:jobA"
            assert share_principal_of("cron:jobB") == "cron:jobB"
    finally:
        sharing_fabric.set_share_principal_reader(None)


@pytest.mark.parametrize(
    "reader", [None, lambda key: ("", True), lambda key: (_ for _ in ()).throw(RuntimeError("x"))]
)
def test_an_unreadable_person_is_a_scope_of_one(reader):
    sharing_fabric.set_share_principal_reader(reader)
    try:
        assert share_principal_of(WORKER_A) == WORKER_A
    finally:
        sharing_fabric.set_share_principal_reader(None)


# -- resolve: Bots and the preview ------------------------------------------


def _cfg(on: bool):
    return SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={"chat_runtime_sharing": on}),
        agent=SimpleNamespace(chat_runtime_sharing_max_sessions=10),
    )


class _Provider(_PlacementProvider):
    def __init__(self, key: str, member: bool) -> None:
        super().__init__(backend=ACP_BACKEND_KAS)
        self._key = key
        self.member_context = member

    def _owning_session_key(self) -> str:
        return self._key


def _resolve(provider, *, on=True, people=None, scopes=None, work_dir="/w"):
    people = people or {}
    scopes = scopes or {}

    async def scenario():
        sharing_fabric.set_share_principal_reader(lambda key: _person(people.get(key, ALICE)))
        try:
            with (
                patch("kiro_crew.config.live.snapshot", return_value=_cfg(on)),
                patch.object(chat_share_fabric, "kas_chat_sharing_ready", return_value=True),
                patch.object(
                    chat_share_fabric, "agent_spawns_native_subagents", return_value=False
                ),
                patch.object(
                    chat_share_fabric,
                    "member_scope_of",
                    side_effect=lambda k: scopes.get(k, ("", "")),
                ),
            ):
                return await resolve_chat_share(
                    provider,
                    work_dir=work_dir,
                    agent="kirocrew-worker",
                    sandbox_mode="auto",
                    extra_env={},
                    mcp_gateway_overlay=None,
                    mcp_gateway_socket=None,
                    configured_model="",
                    launch_agent="",
                    remote_workspace=False,
                )
        finally:
            sharing_fabric.set_share_principal_reader(None)

    return asyncio.run(scenario())


def test_folders_with_opposite_code_intelligence_never_share_a_kas_process(tmp_path, monkeypatch):
    """KAS takes ``codeIntelligence`` once, at ``initialize``, from the founder's
    folder: a session whose own folder says otherwise must found its own process."""
    import kiro_crew.acp.kas_cli_settings as kas_cli_settings

    monkeypatch.setattr(kas_cli_settings, "kiro_home", lambda: tmp_path / "home")
    on, also_on, off = (tmp_path / name for name in ("on", "also-on", "off"))
    for folder in (on, also_on, off):
        (folder / ".kiro" / "settings").mkdir(parents=True)
    (off / ".kiro" / "settings" / "cli.json").write_text(
        '{"chat.enableCodeIntelligence": false}', encoding="utf-8"
    )
    keys = [
        _resolve(_Provider(WORKER_A, member=False), work_dir=str(folder)).key
        for folder in (on, also_on, off)
    ]
    if sys.platform != "darwin":  # macOS keys the folder itself
        assert keys[0] == keys[1]
    assert keys[0] != keys[2]


BOT = ("kirocrew-team-lead", "bot-store")
OTHER_BOT = ("fund-manager", "fund-store")


def test_two_sessions_of_one_bot_share_across_trees():
    bot = _resolve(_Provider(LEAD, member=True), scopes={LEAD: BOT})
    worker = _resolve(_Provider(OTHER_LEAD, member=True), scopes={OTHER_LEAD: BOT})
    assert bot is not None and worker is not None
    assert bot.key == worker.key
    assert worker.key.trust_scope == (ALICE, "", "")
    assert worker.tree_kind == "bot"


@pytest.mark.parametrize(
    "scope",
    [OTHER_BOT, ("kirocrew-team-lead", "another-store"), ("", "")],
    ids=["another_bot", "another_store", "plain_chat"],
)
def test_one_person_s_kas_sessions_of_another_bot_or_store_share(scope):
    bot = _resolve(_Provider(LEAD, member=True), scopes={LEAD: BOT})
    other = _resolve(_Provider(WORKER_A, member=bool(scope[0])), scopes={WORKER_A: scope})
    assert bot is not None and other is not None
    assert bot.key == other.key


def test_one_person_s_kas_chats_on_two_memory_stores_share():
    work = _resolve(_Provider(LEAD, member=False), scopes={LEAD: ("", "work")})
    home = _resolve(_Provider(WORKER_A, member=False), scopes={WORKER_A: ("", "personal")})
    assert work is not None and home is not None
    assert work.key == home.key


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
def test_off_kas_two_bots_or_stores_never_share_under_one_person(backend):
    def key(session_key, scope):
        return make_placement(
            provider=_PlacementProvider(backend=backend),
            session_key=session_key,
            principal=ALICE,
            member_scope=scope,
        ).key

    assert key(WORKER_A, BOT) != key(WORKER_B, OTHER_BOT)
    assert key(WORKER_A, ("", "work")) != key(WORKER_B, ("", "personal"))
    assert key(WORKER_A, BOT) == key(WORKER_B, BOT)


def test_an_unreadable_execution_record_is_a_store_of_its_own(monkeypatch):
    import kiro_crew.execution_context as ec

    def boom(key):
        raise OSError("unreadable")

    monkeypatch.setattr(ec, "read_session_execution", boom)
    assert sharing_fabric.member_scope_of("dashboard:a") != sharing_fabric.member_scope_of(
        "dashboard:b"
    )
    assert sharing_fabric.member_scope_of("dashboard:a")[0] == ""


def test_a_bot_session_whose_member_record_is_unreadable_is_refused():
    assert _resolve(_Provider(WORKER_A, member=True), scopes={}) is None


def test_two_peoples_sessions_of_one_bot_never_share():
    alice = _resolve(_Provider(LEAD, member=True), people={LEAD: ALICE}, scopes={LEAD: BOT})
    bob = _resolve(_Provider(WORKER_A, member=True), people={WORKER_A: BOB}, scopes={WORKER_A: BOT})
    assert alice is not None and bob is not None
    assert alice.key != bob.key


def test_two_bots_share_a_kas_key_under_one_person():
    a = make_placement(
        provider=_PlacementProvider(backend=ACP_BACKEND_KAS),
        session_key=WORKER_A,
        principal=ALICE,
        member_scope=BOT,
    )
    b = make_placement(
        provider=_PlacementProvider(backend=ACP_BACKEND_KAS),
        session_key=WORKER_B,
        principal=ALICE,
        member_scope=OTHER_BOT,
    )
    assert a.key == b.key


def test_a_resolved_loader_free_worker_keys_its_agent():
    with patch.object(chat_share_fabric, "agent_pins_tool_surface", return_value=True):
        placement = _resolve(_Provider(WORKER_A, member=False))
    assert placement is not None and placement.key.agent == "kirocrew-worker"


def test_a_backend_that_never_shares_reads_no_person_and_no_member_record():
    walked: list[str] = []
    provider = _Provider(WORKER_A, member=True)
    provider._client.backend = ACP_BACKEND_KIRO

    async def scenario():
        sharing_fabric.set_share_principal_reader(lambda key: walked.append(key) or _person(ALICE))
        try:
            with (
                patch("kiro_crew.config.live.snapshot", return_value=_cfg(True)),
                patch.object(chat_share_fabric, "member_scope_of") as scope,
            ):
                placed = await resolve_chat_share(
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
                return placed, scope.call_count
        finally:
            sharing_fabric.set_share_principal_reader(None)

    placed, scope_reads = asyncio.run(scenario())
    assert placed is None
    assert walked == [] and scope_reads == 0


def test_a_chat_is_placed_in_its_creator_s_scope():
    worker = _resolve(_Provider(WORKER_A, member=False), people={WORKER_A: BOB})
    assert worker is not None
    assert worker.key.trust_scope == (BOB, "", "")
    assert worker.tree_kind == "chat"


def test_the_preview_off_reads_no_person_and_places_nothing(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    asked: list[str] = []

    async def scenario():
        sharing_fabric.set_share_principal_reader(lambda key: asked.append(key) or _person(ALICE))
        try:
            with patch("kiro_crew.config.live.snapshot", return_value=_cfg(False)):
                return await resolve_chat_share(
                    _Provider(WORKER_A, member=False),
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
        finally:
            sharing_fabric.set_share_principal_reader(None)

    assert asyncio.run(scenario()) is None
    assert asked == []


def test_a_cron_run_is_shared_for_its_jobs_owner():
    """A cron run's person is the tab ``cron_add`` saw as a live person's."""
    from kiro_crew.dashboard.chat_share_readers import _share_principal

    jobs = {
        "nightly": SimpleNamespace(person_owner_key=f"dashboard:{LEAD}"),
        "loop": SimpleNamespace(person_owner_key="cron:nightly"),
        "orphan": SimpleNamespace(person_owner_key=""),
    }
    state = SimpleNamespace(
        _slots={LEAD: _creator_slot(LEAD, ALICE)},
        crons=SimpleNamespace(get_job=jobs.get),
    )
    from kiro_crew.shared_crew.attribution import individual_principal_id as person

    assert person(_share_principal(state, "cron:nightly")) == ALICE
    assert person(_share_principal(state, "cron:nightly:3f9a1c2e")) == ALICE
    # An owner that is itself a cron, a missing owner or a missing job: no person.
    assert person(_share_principal(state, "cron:loop")) == ""
    assert person(_share_principal(state, "cron:orphan")) == ""
    assert person(_share_principal(state, "cron:gone")) == ""


def test_a_kas_session_payload_reads_its_own_folder_not_the_processes():
    """A session joining a process founded in another folder has its spec, gates and
    sub-agent targets projected from its own folder."""
    from unittest.mock import AsyncMock

    from kiro_crew.acp.harness.base import SessionExtras
    from kiro_crew.acp.runtime_session_setup import _kas_custom_agents

    harness = SimpleNamespace(session_extras=AsyncMock(return_value=SessionExtras()))
    rt = SimpleNamespace(
        _work_dir="/w/founder",
        _mcp_gateway_overlay=None,
        _agent_capabilities={},
        _harness=harness,
        _refuse_if_loader_unreachable=lambda *a: None,
    )
    asyncio.run(_kas_custom_agents(rt, "a", session_cwd="/w/joiner"))
    assert harness.session_extras.await_args.kwargs["work_dir"] == "/w/joiner"
    asyncio.run(_kas_custom_agents(rt, "a"))
    assert harness.session_extras.await_args.kwargs["work_dir"] == "/w/founder"
