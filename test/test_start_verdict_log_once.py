"""A KAS start states each unchanged projection verdict at INFO once per process.

Every KAS start projects the agent's spec again (``kas_agents.to_client_custom_agent``),
and the projection re-runs the same five decisions each time: an owner-written
``autoApprove`` honoured, an authored ``permissions`` allow not relayed, a write tool
the batch guard keeps asking, a capability a PreToolUse hook covers, and an MCP server
not declared. Each is logged at INFO. With nothing changed, a second start says the
same five lines again, which on a busy install was about 13,700 lines a day.

The lines go to INFO once per verdict and to DEBUG while the verdict holds. A verdict
that changes (another reason, another server, a setting turned off and on) is said
at INFO again. The permission trail beside each line is untouched: every
``audit_decision`` call and every SEL row is still made on every start.
"""

from __future__ import annotations

import logging

import pytest
from kas_agents_helpers import _spec

from kiro_crew.acp import kas_agents
from kiro_crew.platform import governance

HONOURED = "Honoured owner-written autoApprove verbs"
NOT_RELAYING = "not relaying its `permissions` allow"
NOT_AUTO_APPROVING_GUARD = "the batch write guard is on"
NOT_AUTO_APPROVING_HOOK = "a PreToolUse hook covers"
NOT_DECLARING = "not declaring MCP server"

ALL_LINES = (HONOURED, NOT_RELAYING, NOT_AUTO_APPROVING_GUARD, NOT_AUTO_APPROVING_HOOK)


@pytest.fixture
def sel_rows(monkeypatch):
    """Every SEL row the honoured path writes, and an ungoverned host that honours."""
    rows: list[dict] = []
    monkeypatch.setattr(governance, "may_skip_gate_now", lambda ref: True)
    monkeypatch.setattr(governance, "_auto_approve_is_honoured", lambda: True)
    monkeypatch.setattr(
        governance,
        "sel",
        lambda: type("S", (), {"log_api_access": lambda _s, **k: rows.append(k)})(),
    )
    return rows


@pytest.fixture
def guard_on(monkeypatch):
    from kiro_crew.acp import batch_guard

    state = {"on": True}
    monkeypatch.setattr(batch_guard, "guard_settings", lambda: (state["on"], ()))
    return state


@pytest.fixture
def decisions(monkeypatch):
    """Every permission decision the projection reports for the session trail."""
    seen: list[tuple] = []
    monkeypatch.setattr(
        kas_agents,
        "_audit_permission_decision",
        lambda refs, outcome, reason, agent_id: seen.append((agent_id, refs, outcome, reason)),
    )
    return seen


def _agent_spec(**over):
    return _spec(
        tools=["*"],
        allowedTools=["@kirocrew-core/send_message", "@own"],
        permissions={"rules": [{"capability": "mcp", "effect": "allow", "match": ["own"]}]},
        mcpServers={
            "kirocrew-core": {"command": "x"},
            "own": {"command": "y", "autoApprove": ["read_it"]},
            "off": {"command": "z", "disabled": True},
        },
        **over,
    )


def _start(agent_id: str = "worker", spec=None, hooks: tuple[str, ...] = ("execute_bash",)):
    return kas_agents.to_client_custom_agent(
        agent_id, spec or _agent_spec(), "p", pre_tool_hook_matchers=hooks
    )


def _info(caplog, text: str) -> int:
    return sum(1 for r in caplog.records if r.levelno == logging.INFO and text in r.getMessage())


def _debug(caplog, text: str) -> int:
    return sum(1 for r in caplog.records if r.levelno == logging.DEBUG and text in r.getMessage())


def test_a_second_start_with_the_same_verdicts_says_none_of_them_at_info(
    caplog, sel_rows, guard_on, decisions
):
    caplog.set_level(logging.DEBUG)
    first = _start()
    for text in (*ALL_LINES, NOT_DECLARING):
        assert _info(caplog, text) == 1, text
    rows, trail = len(sel_rows), len(decisions)
    assert rows and trail

    second = _start()
    assert second == first, "the projection itself is unchanged"
    for text in (*ALL_LINES, NOT_DECLARING):
        assert _info(caplog, text) == 1, f"{text!r} was said again at INFO"
        assert _debug(caplog, text) == 1, f"{text!r} left no DEBUG trail"
    assert len(sel_rows) == 2 * rows, "every SEL row is still written on each start"
    assert len(decisions) == 2 * trail, "every permission decision is still reported"


def test_another_agent_with_the_same_spec_says_its_own_verdicts(caplog, sel_rows, guard_on):
    caplog.set_level(logging.INFO)
    _start("worker")
    _start("conductor")
    for text in (NOT_RELAYING, NOT_AUTO_APPROVING_GUARD, NOT_AUTO_APPROVING_HOOK, NOT_DECLARING):
        assert _info(caplog, text) == 2, text
    # The honoured line names a server and no agent: one verdict for both.
    assert _info(caplog, HONOURED) == 1


def test_a_changed_verdict_is_said_again(caplog, sel_rows, guard_on):
    caplog.set_level(logging.INFO)
    _start()
    spec = _agent_spec()
    spec["mcpServers"]["own"]["autoApprove"] = ["read_it", "write_it"]
    spec["mcpServers"]["off"]["disabled"] = "yes"
    spec["mcpServers"]["muted-too"] = {"command": "w", "disabled": True}
    _start(spec=spec, hooks=("fs_write",))
    assert _info(caplog, HONOURED) == 2, "other verbs are another verdict"
    assert _info(caplog, NOT_DECLARING) == 3, "another reason, and another server"
    assert _info(caplog, NOT_AUTO_APPROVING_HOOK) == 2, "another covered capability"
    assert _info(caplog, NOT_RELAYING) == 1
    assert _info(caplog, NOT_AUTO_APPROVING_GUARD) == 1


def test_a_verdict_that_lapses_and_returns_is_said_again(caplog, monkeypatch, sel_rows, guard_on):
    caplog.set_level(logging.INFO)
    _start()
    # Each decision goes the other way for one start: the honour setting off, the
    # guard off, no hook, the allow relayed (no allowedTools list), the server on.
    monkeypatch.setattr(governance, "_auto_approve_is_honoured", lambda: False)
    guard_on["on"] = False
    lapsed = _agent_spec()
    del lapsed["allowedTools"]
    lapsed["mcpServers"]["off"] = {"command": "z"}
    _start(spec=lapsed, hooks=())
    for text in (*ALL_LINES, NOT_DECLARING):
        assert _info(caplog, text) == 1, text

    monkeypatch.setattr(governance, "_auto_approve_is_honoured", lambda: True)
    guard_on["on"] = True
    _start()
    for text in (*ALL_LINES, NOT_DECLARING):
        assert _info(caplog, text) == 2, f"{text!r} returned without being said"


def test_a_read_only_filter_pass_does_not_end_the_honoured_verdict(caplog, sel_rows):
    caplog.set_level(logging.INFO)
    servers = {"own": {"command": "y", "autoApprove": ["read_it"]}}
    governance.strip_ungoverned_auto_approve(servers)
    governance.strip_ungoverned_auto_approve(servers, audit=False)
    governance.strip_ungoverned_auto_approve(servers)
    assert _info(caplog, HONOURED) == 1
    assert len(sel_rows) == 2


def test_a_writer_that_honours_nothing_does_not_end_the_owners_verdict(caplog, sel_rows):
    """An app writer declines the opt-in for its own map; that is not the owner's verdict."""
    caplog.set_level(logging.INFO)
    servers = {"own": {"command": "y", "autoApprove": ["read_it"]}}
    governance.strip_ungoverned_auto_approve(servers)
    governance.strip_ungoverned_auto_approve(servers, honour_owner_written=False)
    governance.strip_ungoverned_auto_approve(servers)
    assert _info(caplog, HONOURED) == 1


def _ceiling(lapsed: bool):
    return kas_agents._ceiling_permitted(
        ["@denied", "fs_read"], "worker", lambda entry: lapsed or entry != "@denied"
    )


def _project(servers: dict):
    return kas_agents.to_client_custom_agent(
        "worker", _spec(mcpServers={"kirocrew-core": {"command": "x"}, **servers}), "p"
    )


def _registry(lapsed: bool):
    return _project({"reg": {"command": "r"} if lapsed else {"type": "registry", "command": "r"}})


def _credential(lapsed: bool):
    return _project({"tp": {"command": "t"} if lapsed else {"command": "t", "env": {"TOK": "s"}}})


def _oauth(oauth: dict):
    from kiro_crew.acp import kas_engine_features

    kas_engine_features.carry_oauth(
        {"url": "https://example.test/mcp", "oauth": dict(oauth)},
        agent_id="worker",
        name="srv",
        logger=logging.getLogger("kiro_crew.acp.kas_agents"),
    )


def _oauth_secret(lapsed: bool):
    _oauth({} if lapsed else {"clientId": "c", "clientSecret": "s"})


def _oauth_mode(lapsed: bool):
    _oauth({} if lapsed else {"mode": "not-a-mode"})


def _no_allow_rule(lapsed: bool):
    from kiro_crew.acp import kas_permissions

    kas_permissions.allowed_tools_to_permissions(
        ["@own"] if lapsed else ["fs_read"], agent_id="worker"
    )


@pytest.mark.parametrize(
    ("text", "run"),
    [
        ("the governance ceiling withholds auto-approval", _ceiling),
        ("withholding MCP server 'reg'", _registry),
        ("not relaying env (TOK) for MCP server 'tp'", _credential),
        ("its oauth block names a clientSecret", _oauth_secret),
        ("oauth.mode 'not-a-mode' is not sent", _oauth_mode),
        ("projecting no KAS allow rule for fs_read", _no_allow_rule),
    ],
    ids=["ceiling", "registry", "credential-fields", "oauth-secret", "oauth-mode", "no-allow"],
)
def test_each_sibling_verdict_is_said_once_and_again_when_it_returns(caplog, decisions, text, run):
    """Six more projection verdicts that run on every start, each on the same terms."""
    caplog.set_level(logging.DEBUG)
    run(lapsed=False)
    run(lapsed=False)
    assert (_info(caplog, text), _debug(caplog, text)) == (1, 1)
    run(lapsed=True)
    run(lapsed=False)
    assert _info(caplog, text) == 2, "a verdict that lapsed and returned is said again"


def test_the_ceiling_withhold_is_still_audited_on_every_start(decisions):
    for _ in range(3):
        _ceiling(lapsed=False)
    assert [d[2:] for d in decisions] == [("withheld", "governance ceiling")] * 3


@pytest.mark.parametrize(
    "skip", [{"disabled": True}, {"type": "registry"}], ids=["muted", "registry"]
)
def test_a_server_skipped_for_one_start_says_its_field_lines_again(caplog, skip):
    """A server the projection skips has no field verdict that start, so they end."""
    caplog.set_level(logging.INFO)
    entry = {
        "url": "https://example.test/mcp",
        "headers": {"Authorization": "Bearer t"},
        "oauth": {"clientId": "c", "clientSecret": "s"},
    }
    _project({"tp": entry})
    _project({"tp": {**entry, **skip}})
    _project({"tp": entry})
    assert _info(caplog, "not relaying headers for MCP server 'tp'") == 2
    assert _info(caplog, "MCP server 'tp': its oauth block names a clientSecret") == 2


def test_nothing_is_remembered_while_the_gate_drops_info(caplog):
    """``agent.log_level`` is WARNING by default; raising it shows the verdict next start."""
    from kiro_crew import verdict_log

    log = logging.getLogger("kiro_crew.test_verdict_log_gate")
    caplog.set_level(logging.WARNING, logger=log.name)
    verdict_log.say(log, ("k",), "verdict %s", "same")
    caplog.set_level(logging.INFO, logger=log.name)
    verdict_log.say(log, ("k",), "verdict %s", "same")
    verdict_log.say(log, ("k",), "verdict %s", "same")
    assert _info(caplog, "verdict same") == 1


def test_the_memo_is_bounded(caplog):
    from kiro_crew import verdict_log

    log = logging.getLogger("kiro_crew.test_verdict_log")
    caplog.set_level(logging.INFO, logger=log.name)
    for i in range(verdict_log.MAX_KEYS + 10):
        verdict_log.say(log, ("k", i), "verdict %s", "same")
    assert len(verdict_log._said) == verdict_log.MAX_KEYS
    # The oldest key was dropped, so it is said once more; the newest is still held.
    verdict_log.say(log, ("k", 0), "verdict %s", "same")
    verdict_log.say(log, ("k", verdict_log.MAX_KEYS + 9), "verdict %s", "same")
    assert _info(caplog, "verdict same") == verdict_log.MAX_KEYS + 11
