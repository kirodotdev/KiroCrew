"""A chat whose agent file refuses every shell command says so and names the file.

kiro-cli's agent upgrade writes a shell ``deny`` on ``*`` into an agent file when
it cannot convert a ``deniedCommands`` entry, and KAS receives that rule as
written. The session-start notice names the agent and the file the rule sits in,
and the ``deniedCommands`` sentences end before saying that a command is not
refused or runs. The rules the engine receives are the same either way.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.acp.harness.kas as kas_mod
import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.kas_agents import spec_keys_without_carrier
from kiro_crew.agent_sdk.spec_hooks import spec_keys_notice

_AGENT = "upgraded"

#: A ``deniedCommands`` entry neither KAS nor Kiro Crew's gate can read, so the
#: session-start notice names it as having no effect.
_UNREAD_DENY = r".*git\s+(-\S+\s+[^-]\S*\s+|-\S+\s+)*push\s+.*[\s:]\+?(main|mainline)(\s.*|$)"


@pytest.fixture
def agents_dir(monkeypatch, tmp_path) -> Path:
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return user


def _deny(**fields) -> dict:
    return {"capability": "shell", "effect": "deny", **fields}


def _spec(*rules: dict, **extra) -> dict:
    """An agent file that still holds its kiro-cli ``deniedCommands``."""
    spec = {
        "name": _AGENT,
        "prompt": "p",
        "tools": ["read", "shell"],
        "allowedTools": ["read"],
        "toolsSettings": {"shell": {"deniedCommands": [_UNREAD_DENY]}},
        **extra,
    }
    if rules:
        spec["permissions"] = {"rules": list(rules)}
    return spec


def _write(agents_dir: Path, spec: dict) -> Path:
    path = agents_dir / f"{_AGENT}.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


async def _start(agents_dir: Path, spec: dict) -> tuple[list[str], list[dict]]:
    """The session-start lines that name the agent's file, and the shell rules sent."""
    path = _write(agents_dir, spec)
    extras = await KasHarness().session_extras(_AGENT, work_dir=None)
    entry = next(a for a in extras.custom_agents if a["id"] == _AGENT)
    rules = (entry.get("permissions") or {}).get("rules") or []
    lines = (extras.withheld_credentials_notice or "").split("\n\n")
    return (
        [line for line in lines if str(path) in line],
        [rule for rule in rules if rule.get("capability") == "shell"],
    )


def _denied_commands_sentence(spec: dict) -> str:
    keys = spec_keys_without_carrier(spec, translates_tools_settings=True)
    return spec_keys_notice(_AGENT, keys)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rule",
    [_deny(match=["*"]), _deny(match=["*", "*git*push*"]), _deny()],
    ids=["star-alone", "star-among-others", "no-match"],
)
async def test_a_file_that_refuses_every_shell_command_is_named_at_chat_start(agents_dir, rule):
    lines, sent = await _start(agents_dir, _spec(rule))

    assert len(lines) == 1
    assert _AGENT in lines[0]
    assert rule in sent, "the file's own deny still reaches the engine as written"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rules",
    [
        (),
        (_deny(match=["git push*"]),),
        (_deny(match=["*"], exclude=["ls*"]),),
        ({"capability": "shell", "effect": "ask", "match": ["*"]},),
        ({"capability": "fs_write", "effect": "deny", "match": ["*"]},),
    ],
    ids=["no-block", "some-commands", "all-but-excluded", "ask", "another-capability"],
)
async def test_a_file_that_lets_a_command_through_gets_no_line(agents_dir, rules):
    lines, _sent = await _start(agents_dir, _spec(*rules))

    assert lines == []


@pytest.mark.asyncio
async def test_a_block_that_is_not_sent_gets_no_line(agents_dir):
    """A block with a key the projection cannot read is refused whole, so its rule refuses nothing."""
    spec = _spec(_deny(match=["*"]))
    spec["permissions"]["notAKey"] = True

    lines, sent = await _start(agents_dir, spec)

    assert lines == []
    assert _deny(match=["*"]) not in sent


@pytest.mark.asyncio
async def test_a_file_the_upgrade_stamped_also_says_what_to_change(agents_dir):
    plain, _ = await _start(agents_dir, _spec(_deny(match=["*"])))
    stamped, _ = await _start(agents_dir, _spec(_deny(match=["*"]), kiroUpgrade={"revision": 2}))

    assert stamped[0].startswith(plain[0])
    assert len(stamped[0]) > len(plain[0])


@pytest.mark.asyncio
async def test_a_stamped_file_with_no_star_to_replace_says_nothing_more(agents_dir):
    plain, _ = await _start(agents_dir, _spec(_deny()))
    stamped, _ = await _start(agents_dir, _spec(_deny(), kiroUpgrade={"revision": 2}))

    assert stamped == plain


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "both",
    [(_deny(), _deny(match=["*"])), (_deny(match=["*"]), _deny())],
    ids=["no-match-first", "star-first"],
)
async def test_the_star_rule_is_the_one_described_when_both_shapes_are_there(agents_dir, both):
    """A rule with no ``match`` beside the upgrade's ``*`` rule does not hide what to change."""
    plain, _ = await _start(agents_dir, _spec(*both))
    stamped, _ = await _start(agents_dir, _spec(*both, kiroUpgrade={"revision": 2}))

    assert stamped[0].startswith(plain[0])
    assert len(stamped[0]) > len(plain[0])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bystander_rules",
    [(), (_deny(match=["*"]),)],
    ids=["bystander-without-a-rule", "bystander-with-the-same-rule"],
)
async def test_a_linked_spec_is_not_blamed_on_the_file_named_for_the_agent(
    agents_dir, tmp_path, bystander_rules
):
    """The reader follows a link that declares the agent, so the link is the file
    the read took and gets no line; ``<agent>.json`` beside it declares another
    agent and is not the session's spec, whether or not it holds an equal rule."""
    target = tmp_path / "elsewhere" / "spec.json"
    target.parent.mkdir()
    target.write_text(json.dumps(_spec(_deny(match=["*"]))), encoding="utf-8")
    try:
        (agents_dir / "linked.json").symlink_to(target)
    except OSError:
        pytest.skip("this platform does not let the test create a link")
    bystander = {**_spec(*bystander_rules), "name": "someone-else"}
    (agents_dir / f"{_AGENT}.json").write_text(json.dumps(bystander), encoding="utf-8")

    extras = await KasHarness().session_extras(_AGENT, work_dir=None)
    entry = next(a for a in extras.custom_agents if a["id"] == _AGENT)
    sent = (entry.get("permissions") or {}).get("rules") or []

    assert _deny(match=["*"]) in sent, "the linked spec is the one the session runs"
    assert str(agents_dir / f"{_AGENT}.json") not in (extras.withheld_credentials_notice or "")


@pytest.mark.asyncio
async def test_a_linked_spec_removed_during_the_start_is_not_blamed_on_its_neighbour(
    agents_dir, tmp_path, monkeypatch
):
    """The link the session read is removed before the line is built, and
    ``<agent>.json`` beside it declares another agent with the same rule: a lookup
    made after the read would answer that file, so the line names only the file
    the read took."""
    target = tmp_path / "elsewhere" / "spec.json"
    target.parent.mkdir()
    target.write_text(json.dumps(_spec(_deny(match=["*"]))), encoding="utf-8")
    link = agents_dir / "linked.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this platform does not let the test create a link")
    neighbour = agents_dir / f"{_AGENT}.json"
    neighbour.write_text(
        json.dumps({**_spec(_deny(match=["*"])), "name": "someone-else"}), encoding="utf-8"
    )
    read = kas_mod.resolve_projected_spec

    def read_then_remove_the_link(*args, **kwargs):
        resolved = read(*args, **kwargs)
        link.unlink()
        return resolved

    monkeypatch.setattr(kas_mod, "resolve_projected_spec", read_then_remove_the_link)

    extras = await KasHarness().session_extras(_AGENT, work_dir=None)
    notice = extras.withheld_credentials_notice or ""

    assert str(neighbour) not in notice
    assert "refuses every shell command" not in notice, "the file the read took is gone"


#: An entry KAS cannot hold as a rule and Kiro Crew's gate can read, so the
#: session-start notice says what the gate does with it.
_GATE_ONLY_DENY = r"docker\s+push.*"


def _with_denied(entry: str, *rules: dict) -> dict:
    spec = _spec(*rules)
    spec["toolsSettings"] = {"shell": {"deniedCommands": [entry]}}
    return spec


@pytest.mark.parametrize("entry", [_UNREAD_DENY, _GATE_ONLY_DENY], ids=["unread", "gate-only"])
def test_the_denied_commands_sentence_stops_saying_a_command_gets_through(entry):
    """With every command refused, the sentence keeps what it names and loses only its ending."""
    legacy = _denied_commands_sentence(_with_denied(entry))
    refused = _denied_commands_sentence(_with_denied(entry, _deny(match=["*", "*git*push*"])))

    assert entry in refused
    assert legacy.startswith(refused.removesuffix("."))
    assert len(legacy) > len(refused)


@pytest.mark.parametrize("entry", [_UNREAD_DENY, _GATE_ONLY_DENY], ids=["unread", "gate-only"])
@pytest.mark.parametrize(
    "rule",
    [_deny(match=["git push*"]), _deny(match=["*"], exclude=["ls*"])],
    ids=["some-commands", "all-but-excluded"],
)
def test_the_denied_commands_sentence_is_whole_while_a_command_gets_through(entry, rule):
    whole = _denied_commands_sentence(_with_denied(entry))

    assert _denied_commands_sentence(_with_denied(entry, rule)) == whole


# ── the surfaces with no file of their own to name ───────────────────────────


def _link_to(agents_dir: Path, tmp_path: Path, spec: dict) -> tuple[Path, Path]:
    target = tmp_path / "elsewhere" / "spec.json"
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(spec), encoding="utf-8")
    link = agents_dir / f"{_AGENT}.json"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this platform does not let the test create a link")
    return link, target.resolve()


async def _notice(agent: str = _AGENT, **kwargs) -> str:
    extras = await KasHarness().session_extras(agent, work_dir=None, **kwargs)
    return extras.withheld_credentials_notice or ""


def _refused_line(notice: str) -> str:
    """The one notice line that says every shell command is refused, else ``""``."""
    return next((n for n in notice.split("\n\n") if "refuses every shell" in n), "")


@pytest.mark.asyncio
async def test_a_linked_agent_file_is_named_with_the_file_it_points_to(agents_dir, tmp_path):
    link, target = _link_to(
        agents_dir, tmp_path, _spec(_deny(match=["*"]), kiroUpgrade={"revision": 2})
    )

    line = _refused_line(await _notice())

    assert str(link) in line and str(target) in line
    assert line.index(str(target)) < line.index(str(link)), "the file to edit comes first"
    assert "Replace * there" in line and "new chat" in line


@pytest.mark.asyncio
async def test_a_link_whose_file_lets_a_command_through_gets_no_line(agents_dir, tmp_path):
    _link_to(agents_dir, tmp_path, _spec(_deny(match=["git push*"])))

    assert "refuses every shell command" not in await _notice()


_APP = "mail-helper"


def _owned_by_app(monkeypatch, agents_dir: Path, *, enabled: bool = True) -> Path:
    """An installed app ``mail-helper`` declares the agent; its registered file's path."""
    import kiro_crew.apps.bridges as bridges
    import kiro_crew.apps.manager as manager

    owner = SimpleNamespace(app=_APP, label="Mail Helper", enabled=enabled)
    monkeypatch.setattr(manager, "owning_app_for_agent", lambda agent, **_k: owner)
    monkeypatch.setattr(bridges, "_kiro_agents_dir", lambda: agents_dir)
    return agents_dir / f"{_APP}--{_AGENT}.json"


@pytest.mark.asyncio
async def test_an_app_agent_names_the_app_and_its_registered_file(agents_dir, monkeypatch):
    registered = _owned_by_app(monkeypatch, agents_dir)
    registered.write_text(json.dumps(_spec(_deny(match=["*"]))), encoding="utf-8")

    line = _refused_line(await _notice())

    assert "Mail Helper" in line and str(registered) in line
    assert "Replace * there" in line, "registration keeps a person's edit to that file"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False], ids=["enabled-app", "disabled-app"])
async def test_a_person_s_own_file_of_an_app_agent_name_keeps_the_plain_line(
    agents_dir, monkeypatch, enabled
):
    """The rule was read from the person's own ``<agent>.json``, not the app's copy."""
    path = _write(agents_dir, _spec(_deny(match=["*"])))
    _owned_by_app(monkeypatch, agents_dir, enabled=enabled)

    line = _refused_line(await _notice())

    assert str(path) in line
    assert "Mail Helper" not in line


@pytest.mark.asyncio
async def test_an_app_agent_that_lets_a_command_through_gets_no_line(agents_dir, monkeypatch):
    registered = _owned_by_app(monkeypatch, agents_dir)
    registered.write_text(json.dumps(_spec(_deny(match=["git push*"]))), encoding="utf-8")

    assert "refuses every shell command" not in await _notice()


@pytest.mark.asyncio
async def test_a_session_bound_to_an_app_spec_names_the_app(agents_dir, monkeypatch):
    import kiro_crew.apps.agent_launch as agent_launch

    bound = _spec(_deny(match=["*"]))
    monkeypatch.setattr(agent_launch, "read_bound_app_spec", lambda key, agent, **_kw: bound)
    registered = _owned_by_app(monkeypatch, agents_dir)

    line = _refused_line(await _notice(session_key="app-session"))

    assert "Mail Helper" in line and str(registered) in line


_WORKER = "kirocrew-mate-worker"


@pytest.fixture
def bot_file(agents_dir, tmp_path, monkeypatch):
    """The Bot ``pixel``'s own file, whose worker session is ``worker-1``."""
    import kiro_crew.mate_worker as mate_worker

    mates = tmp_path / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member_id, config=None: "pixel")
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key: SimpleNamespace(member_id="pixel"),
    )
    base = {"name": _WORKER, "prompt": "w", "tools": ["*"], "allowedTools": [], "mcpServers": {}}
    (agents_dir / f"{_WORKER}.json").write_text(json.dumps(base), encoding="utf-8")

    def write(*rules: dict) -> Path:
        spec: dict = {"name": "pixel", "prompt": ""}
        if rules:
            spec["permissions"] = {"rules": list(rules)}
        path = mates / "pixel.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return path

    return write


@pytest.mark.asyncio
async def test_a_bot_worker_names_the_bot_file_that_holds_the_rule(bot_file):
    path = bot_file(_deny(match=["*", "*git*push*"]))

    line = _refused_line(await _notice(_WORKER, session_key="worker-1"))

    assert "pixel" in line and str(path) in line
    assert "new chat" not in line, "a Bot has one chat"
    assert "next task" in line


@pytest.mark.asyncio
async def test_a_bot_worker_whose_file_lets_a_command_through_gets_no_line(bot_file):
    bot_file(_deny(match=["git push*"]))

    assert "refuses every shell command" not in await _notice(_WORKER, session_key="worker-1")
