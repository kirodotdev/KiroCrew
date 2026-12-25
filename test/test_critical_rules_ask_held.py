# SPDX-License-Identifier: Apache-2.0
"""The ask policy reaches a crew agent once: in its agent prompt, or in [CRITICAL RULES].

``ASK_CORE`` (``context_assembly/output_contract.py``) is the one ask policy. The
crew kinds carry it at agent rank in their own agent prompt, and the dashboard
and channel ``[CRITICAL RULES]`` carry it as well. Where the agent-rank copy
reaches the model beside the rules from a source the build can see, the rules
are the ``*_ASK_HELD`` twin instead: a one-line pointer in the policy's place.
The two sources are the agent prompt the same message carries in its
``[AGENT SYSTEM PROMPT]`` block, with what a Claude session's envelope holds of it, and,
on KAS, the session's record of the prompt
the engine applied (``template://<agent>#prompt``). Every other case, a sub-agent
included, keeps the full variant, so a session that may not hold the policy is
never left without it (``docs/system-specs/modules/crew-mode.md``, Ask cases and
reroute).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import kiro_crew.config.paths as paths_mod
from kiro_crew import agent, agent_files
from kiro_crew import context as ctx
from kiro_crew import session_head
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    PROVIDER_LABEL_CLAUDE,
    PROVIDER_LABEL_CODEX,
    PROVIDER_LABEL_DEFAULT,
    PROVIDER_LABEL_KAS,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.agent_materialization import conductor_agents, service_agents, worker_agent
from kiro_crew.context import ContextBuilder
from kiro_crew.context_assembly import output_contract as oc
from kiro_crew.memory import MemoryStore
from kiro_crew.skills import SkillsLoader

pytestmark = pytest.mark.usefixtures("ample_host_resources", "close_skills_loaders")

CONDUCTOR = "kirocrew-conductor"
BOT_CONDUCTOR = "kirocrew-mate-conductor"
BOT_WORKER = "kirocrew-mate-worker"
_FULL = {"dashboard": oc._CRITICAL_RULES, "channel": oc._CRITICAL_RULES_CHANNEL}
_TWIN = {"dashboard": oc._CRITICAL_RULES_ASK_HELD, "channel": oc._CRITICAL_RULES_CHANNEL_ASK_HELD}
_KEYS = {"dashboard": "dashboard:chat-1", "channel": "slack:C1:1.0"}


def _record(agent_name: str, prompt: str) -> dict[str, str]:
    return {f"template://{agent_name}#prompt": prompt}


def _charter() -> str:
    return "Charter.\n\n" + oc.ASK_CORE + oc.CONDUCTOR_ASK_TAIL


# ── The twins ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("surface", sorted(_FULL))
def test_each_twin_is_its_variant_with_a_pointer_for_the_core(surface):
    full, twin = _FULL[surface], _TWIN[surface]
    assert full.replace(oc.ASK_CORE, oc._ASK_AT_AGENT_RANK, 1) == twin
    assert oc.ASK_CORE not in twin
    assert twin.count(oc._ASK_AT_AGENT_RANK) == 1
    assert twin.count(oc._LIVE_STATE_RULE) == 1
    # Fixed constants, so marker neutralization keeps either one as the trusted prefix.
    assert full in oc._CRITICAL_RULES_VARIANTS and twin in oc._CRITICAL_RULES_VARIANTS


def test_the_crew_kinds_are_the_agents_whose_own_spec_carries_the_core():
    named = {
        name.removesuffix(".json")
        for name in (
            agent_files.CONDUCTOR_AGENT_FILENAME,
            agent_files.LEDGER_CONDUCTOR_AGENT_FILENAME,
            agent_files.TEAM_LEAD_AGENT_FILENAME,
            agent_files.WORKER_AGENT_FILENAME,
            agent_files.MATE_WORKER_AGENT_FILENAME,
        )
    }
    assert oc.ASK_AT_AGENT_RANK_AGENTS == named
    # Its core joins the [AGENT SYSTEM PROMPT] at render time, not its spec.
    assert agent_files.MATE_CONDUCTOR_AGENT_FILENAME.removesuffix(".json") not in named


# ── The selector ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("surface", sorted(_FULL))
@pytest.mark.parametrize("kind", sorted(oc.ASK_AT_AGENT_RANK_AGENTS))
def test_a_kas_record_that_holds_the_core_gives_the_twin(kind, surface):
    rules = oc._critical_rules_for(
        _KEYS[surface],
        None,
        agent=kind,
        provider_type=PROVIDER_LABEL_KAS,
        held=_record(kind, _charter()),
    )
    assert rules is _TWIN[surface]


@pytest.mark.parametrize(
    "held",
    [
        None,
        {},
        _record(CONDUCTOR, "Charter without the policy."),
        _record("kirocrew-worker", "Charter.\n\n" + oc.ASK_CORE),
    ],
    ids=["no-documents", "empty", "record-without-the-core", "another-agents-record"],
)
@pytest.mark.parametrize("surface", sorted(_FULL))
def test_no_record_of_the_core_keeps_the_full_rules(held, surface):
    rules = oc._critical_rules_for(
        _KEYS[surface], None, agent=CONDUCTOR, provider_type=PROVIDER_LABEL_KAS, held=held
    )
    assert rules is _FULL[surface]


@pytest.mark.parametrize(
    "provider_type", [None, "", PROVIDER_LABEL_DEFAULT, PROVIDER_LABEL_CLAUDE, PROVIDER_LABEL_CODEX]
)
def test_the_record_counts_on_kas_only(provider_type):
    rules = oc._critical_rules_for(
        _KEYS["dashboard"],
        None,
        agent=CONDUCTOR,
        provider_type=provider_type,
        held=_record(CONDUCTOR, _charter()),
    )
    assert rules is oc._CRITICAL_RULES


@pytest.mark.parametrize("name", ["kirocrew", "my-agent", BOT_CONDUCTOR, None])
def test_an_agent_outside_the_crew_kinds_keeps_the_full_rules_on_a_record(name):
    held = _record(name or "kirocrew", _charter())
    rules = oc._critical_rules_for(
        _KEYS["dashboard"], None, agent=name, provider_type=PROVIDER_LABEL_KAS, held=held
    )
    assert rules is oc._CRITICAL_RULES


@pytest.mark.parametrize(
    "provider_type", [None, PROVIDER_LABEL_KAS, PROVIDER_LABEL_CLAUDE, "goose"]
)
@pytest.mark.parametrize("surface", sorted(_FULL))
def test_an_agent_prompt_sent_beside_the_rules_gives_the_twin(provider_type, surface):
    sent = "Bot conductor stub.\n\n" + oc.ASK_CORE + oc.CONDUCTOR_ASK_TAIL
    rules = oc._critical_rules_for(
        _KEYS[surface], None, agent=BOT_CONDUCTOR, provider_type=provider_type, agent_prompt=sent
    )
    assert rules is _TWIN[surface]
    without = oc._critical_rules_for(
        _KEYS[surface], None, agent=BOT_CONDUCTOR, provider_type=provider_type, agent_prompt="x"
    )
    assert without is _FULL[surface]


def test_a_subagent_keeps_its_variant_whatever_holds_the_core():
    rules = oc._critical_rules_for(
        "subagent:child",
        None,
        agent=CONDUCTOR,
        provider_type=PROVIDER_LABEL_KAS,
        held=_record(CONDUCTOR, _charter()),
        agent_prompt=_charter(),
    )
    assert rules is oc._CRITICAL_RULES_SUBAGENT


# ── What a turn carries ───────────────────────────────────────────────────────


class _Wire:
    """A live session's handle and runtime: it keeps the record and answers each prompt."""

    def __init__(self, backend: str, work_dir: Path) -> None:
        self.backend = self.acp_backend = backend
        self._work_dir = self.cwd = str(work_dir)
        self._session_id = self.session_id = "native-conversation"
        self._model = self.served_model = ""
        self.process_instance = "process-one"
        self.native_context_documents: dict[str, str] = {}
        self.sent: list[str] = []
        self.is_turn_active = False
        self.prompt = self.stream_command = self.stream_events

    async def stream_events(self, message: str, **_kw: object):
        self.sent.append(str(message))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    def has_active_turn(self) -> bool:
        return False


@pytest.fixture
def conductor_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The goal conductor's spec prompt as its installer writes it."""
    specs = tmp_path / "agents"
    specs.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: specs)
    agent._install_conductor_agent()
    spec = json.loads((specs / agent_files.CONDUCTOR_AGENT_FILENAME).read_text(encoding="utf-8"))
    prompt = spec["prompt"]
    assert oc.ASK_CORE in prompt
    return prompt


def _turn(tmp_path: Path, wire: _Wire, agent_name: str, **kw: object) -> str:
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    kw.setdefault("is_new_session", True)
    message, _ = builder.build_message(
        "hello",
        session_key=_KEYS["dashboard"],
        agent=agent_name,
        context_provider=AcpSessionProvider(wire, wire),  # type: ignore[arg-type]
        project=str(tmp_path),
        **kw,
    )
    return message


def test_a_kas_conductor_start_carries_the_core_once(tmp_path, conductor_prompt):
    """KAS applied the prompt: the engine holds the core, the message only the pointer."""
    wire = _Wire(ACP_BACKEND_KAS, tmp_path)
    wire.native_context_documents.update(_record(CONDUCTOR, conductor_prompt))
    message = _turn(tmp_path, wire, CONDUCTOR)
    assert message.count(oc.ASK_CORE) + conductor_prompt.count(oc.ASK_CORE) == 1
    assert oc._ASK_AT_AGENT_RANK in message


def test_an_engine_that_did_not_apply_the_prompt_starts_with_the_core_in_the_block(
    tmp_path, conductor_prompt
):
    """No record: the whole prompt rides the block, so the core is there, once."""
    message = _turn(tmp_path, _Wire(ACP_BACKEND_KAS, tmp_path), CONDUCTOR)
    assert "[AGENT SYSTEM PROMPT]" in message
    assert message.count(oc.ASK_CORE) == 1
    assert oc._ASK_AT_AGENT_RANK in message


@pytest.mark.parametrize("recorded", [False, True], ids=["no-record", "record"])
def test_a_slim_resume_keeps_the_full_rules(tmp_path, conductor_prompt, recorded):
    """A resume re-sends no agent prompt and reads no record, so the rules keep the core.

    A KAS load writes no ``template://`` record, and the resume build does not ask
    for one: even the record a start would have leaves the full variant. Giving a
    resume the twin needs a record written at load time first.
    """
    wire = _Wire(ACP_BACKEND_KAS, tmp_path)
    if recorded:
        wire.native_context_documents.update(_record(CONDUCTOR, conductor_prompt))
    message = _turn(tmp_path, wire, CONDUCTOR, resumed=True)
    assert "[AGENT SYSTEM PROMPT]" not in message
    assert message.count(oc.ASK_CORE) == 1
    assert oc._ASK_AT_AGENT_RANK not in message


@pytest.mark.parametrize("recorded", [False, True], ids=["no-record", "record"])
def test_a_re_injection_after_a_compaction_carries_the_core_once(
    tmp_path, conductor_prompt, recorded
):
    """The core is in the prompt the engine still holds, else in the re-sent block."""
    wire = _Wire(ACP_BACKEND_KAS, tmp_path)
    if recorded:
        wire.native_context_documents.update(_record(CONDUCTOR, conductor_prompt))
    message = _turn(tmp_path, wire, CONDUCTOR, is_new_session=False, needs_reinjection=True)
    held = conductor_prompt.count(oc.ASK_CORE) if recorded else 0
    assert message.count(oc.ASK_CORE) + held == 1
    assert oc._ASK_AT_AGENT_RANK in message


#: Each shipped agent that conducts or works, with the installer of its spec.
_CREW_INSTALLERS = {
    "kirocrew-conductor": conductor_agents._install_conductor_agent,
    "kirocrew-ledger-conductor": conductor_agents._install_ledger_conductor_agent,
    "kirocrew-pipeline-conductor": conductor_agents._install_pipeline_conductor_agent,
    "kirocrew-security-conductor": conductor_agents._install_security_conductor_agent,
    "kirocrew-team-lead": service_agents._install_team_lead_agent,
    "kirocrew-worker": worker_agent._install_worker_agent,
    BOT_CONDUCTOR: service_agents._install_mate_conductor_agent,
    BOT_WORKER: service_agents._install_mate_worker_agent,
}


def _agent_block(message: str) -> str:
    """The body of *message*'s agent prompt block, or ``""``."""
    opener, closer = "[AGENT SYSTEM PROMPT]\n", "\n[END AGENT SYSTEM PROMPT]\n"
    _, found, rest = message.partition(opener)
    return rest.split(closer, 1)[0] if found else ""


@pytest.mark.parametrize("name", sorted(_CREW_INSTALLERS))
def test_no_crew_kind_is_without_its_prompt_after_a_compaction(tmp_path, monkeypatch, name):
    """KAS holds the spec prompt; the next message carries every line the spec lacks.

    A Bot's conductor and worker run on the managed stub, so their contract is in
    the block alone and the block stays whole.
    """
    specs = tmp_path / "specs"
    specs.mkdir()
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: specs)
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: specs / "mates")
    _CREW_INSTALLERS[name]()
    (spec_path,) = specs.rglob(f"{name}.json")
    held = json.loads(spec_path.read_text(encoding="utf-8"))["prompt"]

    def after_compaction(record: dict[str, str]) -> str:
        wire = _Wire(ACP_BACKEND_KAS, tmp_path)
        wire.native_context_documents.update(record)
        return _turn(tmp_path, wire, name, is_new_session=False, needs_reinjection=True)

    whole = _agent_block(after_compaction({}))
    message = after_compaction(_record(name, held))
    rest = _agent_block(message)
    engine = held.translate(ctx._MULTIBYTE_TABLE)
    assert whole and set(whole.splitlines()) <= {*engine.splitlines(), *rest.splitlines()}
    assert (rest == whole) is (name in (BOT_CONDUCTOR, BOT_WORKER))
    # The ask policy too: in the held prompt, in the block, or in the rules.
    assert message.count(oc.ASK_CORE) + held.count(oc.ASK_CORE) == 1


@pytest.mark.parametrize("compacted", [False, True], ids=["start", "after-a-compaction"])
def test_on_claude_the_core_is_in_the_envelope_alone(tmp_path, conductor_prompt, compacted):
    """The system prompt holds the core, through a compaction too: the rules point at it."""
    wire = _Wire(ACP_BACKEND_CLAUDE, tmp_path)
    wire.native_context_documents.update(_record(CONDUCTOR, conductor_prompt))
    message = _turn(
        tmp_path, wire, CONDUCTOR, is_new_session=not compacted, needs_reinjection=compacted
    )
    assert message.count(oc.ASK_CORE) + conductor_prompt.count(oc.ASK_CORE) == 1
    assert oc._ASK_AT_AGENT_RANK in message


def test_a_claude_resume_carries_the_core_once(tmp_path, conductor_prompt):
    """In the prompt it re-sends, or in the rules when the history holds that prompt."""
    wire = _Wire(ACP_BACKEND_CLAUDE, tmp_path)
    wire.native_context_documents.update(_record(CONDUCTOR, conductor_prompt))
    message = _turn(tmp_path, wire, CONDUCTOR, resumed=True)
    assert "[AGENT SYSTEM PROMPT]" in message and oc._ASK_AT_AGENT_RANK in message
    assert message.count(oc.ASK_CORE) == 1

    session_head.note_replayed(wire.native_context_documents, message)
    again = _turn(tmp_path, wire, CONDUCTOR, resumed=True)
    assert "[AGENT SYSTEM PROMPT]" not in again and oc._ASK_AT_AGENT_RANK not in again
    assert again.count(oc.ASK_CORE) == 1


def test_the_bot_conductor_start_carries_the_core_once(tmp_path):
    """Its core is added at render time, so it rides its block, and the rules point at it."""
    message = _turn(tmp_path, _Wire(ACP_BACKEND_KAS, tmp_path), BOT_CONDUCTOR)
    assert message.count(oc.ASK_CORE) == 1
    assert oc._ASK_AT_AGENT_RANK in message


def test_the_default_agent_start_keeps_the_full_rules(tmp_path):
    message = _turn(tmp_path, _Wire(ACP_BACKEND_KAS, tmp_path), "kirocrew")
    assert message.count(oc.ASK_CORE) == 1
    assert oc._ASK_AT_AGENT_RANK not in message
