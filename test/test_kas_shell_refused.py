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
