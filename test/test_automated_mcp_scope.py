"""``automated_mcp_scope``: what MCP servers a session automation starts carries.

Pinned here: the per-kind default (worker, sub-agent, step), that only the agents
built from the person's MCP page are narrowed by default, that a child never gets
more than its starter, the positive backend set, the bare step record, and the
"Not given" line.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from kiro_crew import automated_mcp_scope as scope
from kiro_crew import worker_mcp_selection as sel
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_PI,
)
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, execution_from_record

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

DEFAULT = "kirocrew"
WORKER = "kirocrew-worker"
NAMED = "my-reviewer"
CONDUCTOR = "kirocrew-conductor"


def _spec(name: str = DEFAULT) -> dict:
    servers = {
        n: {"command": n}
        for n in ("kirocrew-core", "kirocrew-cron", "kirocrew-guide", "kirocrew-mate")
    }
    servers.update(slack={"command": "slack-mcp"}, puppeteer={"command": "npx"})
    return {"name": name, "tools": [f"@{n}" for n in servers], "mcpServers": servers}


def _execution(template: str = DEFAULT, selection=None, bare: bool = False) -> ExecutionContext:
    return ExecutionContext(
        None,
        MemoryStoreRef("default"),
        "template",
        template,
        mcp_selection=selection,
        mcp_bare=bare,
    )


def _kept(spec: dict) -> set[str]:
    return {n for n, e in spec["mcpServers"].items() if not e.get("disabled")}


@pytest.fixture(autouse=True)
def _no_scope_mutes(_floor_monkeypatch):
    from kiro_crew import mcp_cleanup

    _floor_monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset())


# ── the default, per kind ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "template", "caller", "crew", "member", "expected"),
    [
        (scope.KIND_WORKER, WORKER, CONDUCTOR, None, None, ((), False)),
        (scope.KIND_WORKER, WORKER, "kirocrew", None, None, ((), False)),
        (scope.KIND_WORKER, WORKER, "kirocrew-mate-conductor", None, None, ((), False)),
        (scope.KIND_WORKER, "kirocrew", "kirocrew", None, None, None),
        (scope.KIND_WORKER, "kirocrew-mate-worker", CONDUCTOR, "bot", None, ((), False)),
        (scope.KIND_SUBAGENT, DEFAULT, "", None, None, ((), False)),
        (scope.KIND_SUBAGENT, WORKER, "", None, None, ((), False)),
        (scope.KIND_SUBAGENT, NAMED, "", None, None, None),
        (scope.KIND_SUBAGENT, DEFAULT, "", None, "bot", None),
        (scope.KIND_STEP, DEFAULT, "", None, None, ((), True)),
        (scope.KIND_STEP, WORKER, "", None, None, ((), True)),
        (scope.KIND_STEP, NAMED, "", None, None, None),
    ],
    ids=[
        "conductors-worker",
        "any-agents-worker",
        "a-bot-conductors-template-worker",
        "a-default-agent-child-keeps-everything",
        "a-bots-own-worker",
        "subagent-default-agent",
        "subagent-worker-template",
        "subagent-named-agent",
        "subagent-member-run",
        "step-default-agent",
        "step-worker-template",
        "step-named-agent",
    ],
)
def test_the_default_per_kind(kind, template, caller, crew, member, expected):
    assert (
        scope.start_default(kind, template, caller_agent=caller, crew=crew, member=member)
        == expected
    )


def test_a_sub_agent_on_the_default_agent_keeps_only_kirocrew_core():
    child, receipt = scope.child_selection(
        scope.KIND_SUBAGENT,
        None,
        _execution(),
        template=DEFAULT,
        backend=ACP_BACKEND_KAS,
        spec=_spec(),
    )

    assert child.mcp_selection == () and child.mcp_bare is False
    narrowed = sel.narrowed_spec(_spec(), child.mcp_selection, child.mcp_bare)
    assert _kept(narrowed) == {"kirocrew-core"}
    assert receipt["mcp_servers_left_out"] == [
        "kirocrew-cron",
        "kirocrew-guide",
        "kirocrew-mate",
        "puppeteer",
        "slack",
    ]


def test_a_named_server_is_kept_for_a_sub_agent():
    child, receipt = scope.child_selection(
        scope.KIND_SUBAGENT,
        ["slack"],
        _execution(),
        template=DEFAULT,
        backend=ACP_BACKEND_KAS,
        spec=_spec(),
    )

    assert child.mcp_selection == ("slack",)
    assert _kept(sel.narrowed_spec(_spec(), ("slack",))) == {"kirocrew-core", "slack"}
    assert "slack" not in receipt["mcp_servers_left_out"]


def test_a_step_keeps_nothing_and_can_name_kirocrew_core():
    bare, _ = scope.child_selection(
        scope.KIND_STEP, None, _execution(), template=DEFAULT, backend=ACP_BACKEND_KAS, spec=_spec()
    )
    named, _ = scope.child_selection(
        scope.KIND_STEP,
        ["kirocrew-core"],
        _execution(),
        template=DEFAULT,
        backend=ACP_BACKEND_KAS,
        spec=_spec(),
    )

    assert (bare.mcp_selection, bare.mcp_bare) == ((), True)
    assert _kept(sel.narrowed_spec(_spec(), (), True)) == set()
    assert named.mcp_selection == ("kirocrew-core",)
    assert _kept(sel.narrowed_spec(_spec(), ("kirocrew-core",), True)) == {"kirocrew-core"}


def test_a_named_agent_keeps_its_own_servers_with_nothing_named():
    child, receipt = scope.child_selection(
        scope.KIND_SUBAGENT,
        None,
        _execution(NAMED),
        template=NAMED,
        backend=ACP_BACKEND_KAS,
        spec=_spec(NAMED),
    )

    assert child.mcp_selection is None and receipt == {}


def _bot_run(member_id: str | None) -> ExecutionContext:
    """A Bot's run on the default agent. With no *member_id*, an older Bot's record,
    which names the Bot by its selection alone (``ExecutionContext.with_template``)."""
    store = MemoryStoreRef("helper-store", member_id) if member_id else MemoryStoreRef("default")
    return ExecutionContext(member_id, store, "member", DEFAULT, selection_name="helper")


@pytest.mark.parametrize("member_id", ["helper", None], ids=["member-id", "selection-only"])
@pytest.mark.parametrize("kind", [scope.KIND_SUBAGENT, scope.KIND_STEP])
def test_a_bots_run_on_the_default_agent_keeps_every_server(kind, member_id):
    run = _bot_run(member_id)
    child, receipt = scope.child_selection(
        kind, None, run, template=DEFAULT, backend=ACP_BACKEND_KAS, spec=_spec()
    )

    assert child.mcp_selection is None and child.mcp_bare is False and receipt == {}
    assert scope.run_member(run) == "helper"


def test_a_bots_step_with_nothing_named_is_bound_as_it_is():
    run = _bot_run(None)

    assert scope.step_execution(run, None) is run
    assert scope.step_receipt(run, None) == {}


def test_only_a_member_selection_names_a_bot():
    assert scope.run_member(_execution()) is None
    assert scope.run_member(_execution(NAMED)) is None


# ── never more than the starter ────────────────────────────────────────


@pytest.mark.parametrize("kind", [scope.KIND_SUBAGENT, scope.KIND_STEP])
def test_a_child_cannot_name_what_its_starter_lacks(kind):
    starter = _execution(selection=("slack",))

    with pytest.raises(sel.SelectionRefused) as exc:
        scope.child_selection(
            kind, ["puppeteer"], starter, template=DEFAULT, backend=ACP_BACKEND_KAS, spec=_spec()
        )

    assert exc.value.code == sel.UNKNOWN_CODE


def test_a_narrowed_starters_child_with_nothing_named_stays_inside_it():
    child, _ = scope.child_selection(
        scope.KIND_SUBAGENT,
        None,
        _execution(selection=("slack",)),
        template=DEFAULT,
        backend=ACP_BACKEND_KAS,
        spec=_spec(),
    )

    assert set(child.mcp_selection) <= {"slack"}


def test_a_bare_starters_child_cannot_take_back_kirocrew_core():
    with pytest.raises(sel.SelectionRefused):
        scope.child_selection(
            scope.KIND_SUBAGENT,
            ["kirocrew-cron"],
            _execution(selection=(), bare=True),
            template=DEFAULT,
            backend=ACP_BACKEND_KAS,
            spec=_spec(),
        )


# ── backends ───────────────────────────────────────────────────────────


def test_off_the_set_a_list_is_refused_and_the_default_keeps_every_server():
    with pytest.raises(sel.SelectionRefused) as exc:
        scope.child_selection(
            scope.KIND_SUBAGENT,
            ["slack"],
            _execution(),
            template=DEFAULT,
            backend=ACP_BACKEND_KIRO,
            spec=_spec(),
        )
    child, receipt = scope.child_selection(
        scope.KIND_SUBAGENT,
        None,
        _execution(),
        template=DEFAULT,
        backend=ACP_BACKEND_KIRO,
        spec=_spec(),
    )

    assert exc.value.code == sel.UNSUPPORTED_CODE
    assert child.mcp_selection is None
    assert "every MCP server kept" in receipt["mcp_servers_note"]


_MOUNTING = [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_PI]


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, *_MOUNTING, ACP_BACKEND_KIRO])
@pytest.mark.parametrize(
    ("kind", "template", "taken"),
    [
        (scope.KIND_SUBAGENT, DEFAULT, ((), False)),
        (scope.KIND_STEP, DEFAULT, ((), True)),
        (scope.KIND_WORKER, WORKER, ((), False)),
    ],
    ids=["subagent", "step", "dispatched-worker"],
)
def test_the_default_is_taken_on_the_childs_own_backend(kind, template, taken, backend):
    """A sub-agent or step takes its default on KAS only: on claude, codex and pi its
    harness mounts servers from its own config, so it keeps every server, as on main.
    A dispatched worker keeps its default on every backend that can narrow it."""
    child, receipt = scope.child_selection(
        kind,
        None,
        _execution(template),
        template=template,
        backend=backend,
        spec=_spec(template),
        caller_agent=CONDUCTOR,
    )
    narrows = backend == ACP_BACKEND_KAS or (kind == scope.KIND_WORKER and backend in _MOUNTING)
    if narrows:
        assert (child.mcp_selection, child.mcp_bare) == taken
        assert "mcp_servers_note" not in receipt
    else:
        assert child.mcp_selection is None and child.mcp_bare is False
        assert receipt["mcp_servers_note"].startswith("every MCP server kept: on the ")


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, *_MOUNTING])
@pytest.mark.parametrize("kind", [scope.KIND_SUBAGENT, scope.KIND_STEP, scope.KIND_WORKER])
def test_a_named_list_is_honoured_on_every_narrowing_backend(kind, backend):
    child, _receipt = scope.child_selection(
        kind, ["slack"], _execution(), template=DEFAULT, backend=backend, spec=_spec()
    )
    assert child.mcp_selection == ("slack",)


def test_a_narrowed_starters_sub_agent_on_claude_keeps_the_narrowing():
    """The backend test skips a default only: a selection the child inherits stays."""
    child, _receipt = scope.child_selection(
        scope.KIND_SUBAGENT,
        None,
        _execution(selection=("slack",)),
        template=DEFAULT,
        backend=ACP_BACKEND_CLAUDE,
        spec=_spec(),
    )
    assert child.mcp_selection == ("slack",)


def _note(carried: str) -> str:
    return (
        "it keeps this session's narrowing, so of Crew's MCP servers it carries "
        f"{carried}; mcp_servers only narrows that list, so a server outside it cannot "
        "be given to it"
    )


def _with_work(name: str) -> dict:
    spec = _spec(name)
    spec["mcpServers"]["kirocrew-work"] = {"command": "kirocrew-work"}
    spec["tools"].append("@kirocrew-work")
    return spec


_BOT = ExecutionContext(
    "bot", MemoryStoreRef("bot", "bot"), "template", "kirocrew-mate-worker", mcp_selection=()
)
#: (starter record, its children's template, the receipt) per narrowed starter kind. A
#: fork carries its source's record, and a Bot's worker's children take no default.
_STARTERS = {
    "dispatched-worker": (_execution(WORKER, selection=()), WORKER),
    "persons-kas-sub-agent": (_execution(DEFAULT, selection=()), DEFAULT),
    "kas-step": (_execution(DEFAULT, selection=(), bare=True), DEFAULT),
    "fork-of-a-worker": (_execution(WORKER, selection=()), WORKER),
    "bots-worker": (_BOT, "kirocrew-mate-worker"),
}
_RECEIPTS = {
    "dispatched-worker": {"mcp_servers_note": _note("only kirocrew-core, kirocrew-work")},
    "persons-kas-sub-agent": {"mcp_servers_note": _note("only kirocrew-core, kirocrew-work")},
    "kas-step": {"mcp_servers_note": _note("none")},
    "fork-of-a-worker": {"mcp_servers_note": _note("only kirocrew-core, kirocrew-work")},
    "bots-worker": {},
}


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
@pytest.mark.parametrize("kind", [scope.KIND_SUBAGENT, scope.KIND_STEP])
@pytest.mark.parametrize("starter", list(_STARTERS))
def test_a_narrowed_starters_child_is_told_what_it_carries(starter, kind, backend):
    """A child that names nothing, on a backend that takes no default, keeps its narrowed
    starter's record, and the receipt names what that leaves, true for every starter kind."""
    parent, template = _STARTERS[starter]

    child, receipt = scope.child_selection(
        kind, None, parent, template=template, backend=backend, spec=_with_work(template)
    )

    assert child is parent
    assert receipt == _RECEIPTS[starter]


def test_a_child_whose_spec_cannot_be_read_is_told_what_it_keeps():
    child, receipt = scope.child_selection(
        scope.KIND_SUBAGENT,
        None,
        _execution(WORKER, selection=()),
        template=WORKER,
        backend=ACP_BACKEND_CLAUDE,
        spec=None,
    )

    assert receipt == {"mcp_servers_note": _note("only what it keeps")}


def _narrowed_child(parent: ExecutionContext, spec: dict, backend: str) -> dict:
    return scope.child_selection(
        scope.KIND_SUBAGENT, None, parent, template=WORKER, backend=backend, spec=spec
    )[1]


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
def test_a_selected_server_a_scope_mutes_is_not_in_the_receipt(backend, monkeypatch):
    """The receipt lists what ``offer`` gives the child: a scope's switch-off included."""
    from kiro_crew import mcp_cleanup

    monkeypatch.setattr(mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset({"slack"}))
    parent = _execution(WORKER, selection=("slack",))

    receipt = _narrowed_child(parent, _with_work(WORKER), backend)

    assert receipt == {"mcp_servers_note": _note("only kirocrew-core, kirocrew-work")}


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
def test_the_receipt_counts_an_odd_name_and_leaves_a_grant_out(backend):
    """A name that cannot be shown as it is gets counted, and a grant of the starter's
    never reaches its child, so the receipt does not list it."""
    spec = _with_work(WORKER)
    for name in ("odd name;x", "hs-crew"):
        spec["mcpServers"][name] = {"command": "x"}
        spec["tools"].append(f"@{name}")
    parent = replace(_execution(WORKER, selection=("odd name;x",)), mcp_granted=("hs-crew",))

    receipt = _narrowed_child(parent, spec, backend)

    assert receipt == {"mcp_servers_note": _note("only kirocrew-core, kirocrew-work and 1 more")}


def test_a_receipt_whose_list_cannot_be_read_says_what_it_keeps(monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("unreadable")

    monkeypatch.setattr(sel, "offer", broken)
    receipt = _narrowed_child(_execution(WORKER, selection=()), _spec(WORKER), ACP_BACKEND_CODEX)

    assert receipt == {"mcp_servers_note": _note("only what it keeps")}


def test_a_narrowed_starters_child_off_the_set_is_refused():
    with pytest.raises(sel.SelectionRefused) as exc:
        _narrowed_child(_execution(WORKER, selection=()), _with_work(WORKER), ACP_BACKEND_KIRO)
    assert exc.value.code == sel.UNSUPPORTED_CODE


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX])
@pytest.mark.parametrize("kind", [scope.KIND_SUBAGENT, scope.KIND_STEP])
def test_a_persons_child_keeps_every_server_and_says_so(kind, backend):
    child, receipt = scope.child_selection(
        kind, None, _execution(), template=DEFAULT, backend=backend, spec=_spec()
    )

    assert child.mcp_selection is None
    assert receipt == {
        "mcp_servers_note": f"every MCP server kept: on the {backend} backend a start "
        "that names no mcp_servers is not narrowed"
    }


# ── the record and what the child is told ──────────────────────────────


def test_the_bare_mark_round_trips_and_is_omitted_when_off():
    plain = _execution(selection=())
    bare = _execution(selection=(), bare=True)

    assert "mcp_bare" not in plain.to_record()
    assert execution_from_record({"execution_context": bare.to_record()}).mcp_bare is True


def test_the_gate_names_the_server_and_how_a_step_asks(monkeypatch):
    monkeypatch.setattr(sel, "session_scope", lambda key: ((), True))
    monkeypatch.setattr(sel, "session_template", lambda key: DEFAULT)

    reason = sel.gate_refusal("wf-pool:r:0", "kirocrew-core")

    assert reason is not None and reason.startswith(sel.NOT_GIVEN_CODE)
    assert "kirocrew-core was not given to this step" in reason
    assert "mcp_servers" in reason
