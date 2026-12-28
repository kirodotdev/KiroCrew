"""The ``[AWS ACCESS]`` note: a chat is told once per context window what works there.

The common AWS failure is not a refusal, so advice that rides a refusal never
shows. The note rides the turn's context instead. It must not repeat on every
turn, must not be counted as told when its turn never reached the provider, and
must not go to a reader it is not written for.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import deny_guidance as dg
from kiro_crew import mate_worker, session_environment
from kiro_crew.acp.types import PROVIDER_LABEL_KAS, PROVIDER_LABEL_OPENCODE
from kiro_crew.agent_files import (
    AGENT_FILENAME,
    CONDUCTOR_AGENT_FILENAME,
    DISPATCH_ONLY_CONDUCTORS,
    PIPELINE_CONDUCTOR_AGENT_FILENAME,
    SECURITY_CONDUCTOR_AGENT_FILENAME,
    TEAM_LEAD_AGENT_FILENAME,
    WORKER_AGENT_FILENAME,
)
from kiro_crew.config import paths
from kiro_crew.context import ContextBuilder
from kiro_crew.context_blocks import split_blocks
from kiro_crew.crew_mode import CONDUCTOR_ALIASES, CONDUCTOR_TEMPLATES
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
from kiro_crew.memory import MemoryStore
from kiro_crew.messaging.turn_bracket import rollback_skill_bodies

pytestmark = pytest.mark.usefixtures("ample_host_resources")

SESSION = "dashboard:tab-1"
CHILD = "subagent:run-1"
AWS_ACCESS_HEADER = "[AWS ACCESS]"
GOAL_CONDUCTOR = Path(CONDUCTOR_AGENT_FILENAME).stem
TEAM_LEAD = Path(TEAM_LEAD_AGENT_FILENAME).stem

#: The dispatch-only conductor's line, measured at 1,101 B, plus a margin.
_CONDUCTOR_LINE_CEILING = 1_140

#: An ordinary chat's note, measured at 1,168 B, plus a margin.
_CHAT_NOTE_CEILING = 1_210

#: The server that mounts the ``aws_access`` tool, as a spec declares it.
CORE = "kirocrew-core"
_CORE_ENTRY = {"command": "kirocrew", "args": ["mcp", "core"]}

#: What a charter says when its conductor never does a work item's work itself.
_DOES_NO_WORK = (
    "**You never do a work item's work yourself.**",
    "**You never touch the target yourself.**",
)


def _owner():
    """The module under test, imported when a test runs."""
    from kiro_crew.context_assembly import aws_access

    return aws_access


def turn_block(
    builder: ContextBuilder,
    session_key,
    agent,
    *,
    rebuilt: bool = False,
    child_window: bool = False,
    **session: Any,
) -> str:
    return _owner().turn_block(
        builder, session_key, agent, rebuilt=rebuilt, child_window=child_window, **session
    )


def _install(name: str, *, folder: Path | None = None, **over: Any) -> None:
    """Write *name*'s spec, which mounts the core server whole unless *over* says otherwise."""
    spec = {
        "name": name,
        "description": "made-up",
        "prompt": "You help.",
        "tools": ["fs_read", f"@{CORE}"],
        "mcpServers": {CORE: _CORE_ENTRY},
        **over,
    }
    folder = folder or paths.kiro_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


def _charter(agent: str) -> str:
    """The charter *agent*'s installer builds its spec prompt from; an alias reads its target's.

    A shipped conductor missing here fails by name, so a new one is placed on purpose.
    """
    from kiro_crew.agent_parts import spec_prompts

    charters = {
        GOAL_CONDUCTOR: spec_prompts._CONDUCTOR_SYSTEM_PROMPT,
        Path(
            PIPELINE_CONDUCTOR_AGENT_FILENAME
        ).stem: spec_prompts._PIPELINE_CONDUCTOR_SYSTEM_PROMPT,
        Path(
            SECURITY_CONDUCTOR_AGENT_FILENAME
        ).stem: spec_prompts._SECURITY_CONDUCTOR_SYSTEM_PROMPT,
        TEAM_LEAD: spec_prompts._TEAM_LEAD_SYSTEM_PROMPT,
    }
    return charters[CONDUCTOR_ALIASES.get(agent, agent)]


def _notes(prompt: str) -> int:
    """How many notes *prompt* carries. The shipped prompt names the header mid-line."""
    return sum(line.startswith(AWS_ACCESS_HEADER) for line in prompt.splitlines())


@pytest.fixture
def builder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ContextBuilder:
    """A builder on a host whose owner bound no folder."""
    monkeypatch.setattr(_owner(), "_folders_bound", lambda: False)
    return ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))


class TestOncePerContextWindow:
    def test_the_first_turn_carries_it_and_the_next_does_not(self, builder):
        first = turn_block(builder, SESSION, "kirocrew", rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=True)

        assert first.startswith(f"{AWS_ACCESS_HEADER} What works for AWS in this chat.")
        assert first.endswith("\n\n")
        assert turn_block(builder, SESSION, "kirocrew") == ""

    def test_a_new_window_is_told_again(self, builder):
        first = turn_block(builder, SESSION, "kirocrew", rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=True)

        assert turn_block(builder, SESSION, "kirocrew", rebuilt=True) == first

    def test_another_session_is_told_separately(self, builder):
        turn_block(builder, SESSION, "kirocrew", rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=True)

        assert turn_block(builder, "dashboard:tab-2", "kirocrew")

    def test_the_record_is_bounded(self, builder, monkeypatch):
        monkeypatch.setattr(_owner(), "_TOLD_SESSIONS", 2)
        for tab in ("a", "b", "c"):
            turn_block(builder, f"dashboard:{tab}", "kirocrew")

        assert len(builder._aws_access_told) == 2


class TestToldOnlyWhenSent:
    def test_a_turn_that_did_not_land_leaves_the_session_untold(self, builder):
        first = turn_block(builder, SESSION, "kirocrew", rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=False)

        assert turn_block(builder, SESSION, "kirocrew") == first

    def test_a_build_nobody_settled_is_sent_again(self, builder):
        """Two builds of one turn are the same, and a dropped prompt costs nothing."""
        first = turn_block(builder, SESSION, "kirocrew", rebuilt=True)

        assert turn_block(builder, SESSION, "kirocrew") == first
        rollback_skill_bodies(builder, SESSION, landed=True)
        assert turn_block(builder, SESSION, "kirocrew") == ""

    def test_a_later_failed_turn_does_not_take_back_a_note_that_landed(self, builder):
        turn_block(builder, SESSION, "kirocrew", rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=True)
        assert turn_block(builder, SESSION, "kirocrew") == ""
        rollback_skill_bodies(builder, SESSION, landed=False)

        assert turn_block(builder, SESSION, "kirocrew") == ""

    def test_a_failed_turn_that_built_nothing_keeps_a_note_that_landed(self, builder):
        """A slash command or an early return builds no context, and its settle
        must not undo the turn before it."""
        turn_block(builder, SESSION, "kirocrew", rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=True)
        rollback_skill_bodies(builder, SESSION, landed=False)

        assert turn_block(builder, SESSION, "kirocrew") == ""

    def test_settling_a_session_that_built_nothing_is_a_no_op(self, builder):
        rollback_skill_bodies(builder, SESSION, landed=False)
        rollback_skill_bodies(builder, SESSION, landed=True)

        assert builder._aws_access_told == {}


class TestWhoIsNotTold:
    def test_the_guest_agent_gets_none_and_no_record(self, builder):
        assert turn_block(builder, SESSION, "kirocrew-guest", rebuilt=True) == ""
        assert builder._aws_access_told == {}

    def test_a_sub_agents_later_turns_get_none_and_no_record(self, builder):
        """A rebuilt window is not a fresh session: nothing re-injects a child's context."""
        assert turn_block(builder, CHILD, "kirocrew", rebuilt=True) == ""
        assert turn_block(builder, CHILD, "kirocrew") == ""
        assert builder._aws_access_told == {}

    def test_a_turn_with_no_session_key_gets_none(self, builder):
        assert turn_block(builder, None, "kirocrew", rebuilt=True) == ""

    def test_a_minimal_context_turn_gets_none_and_stays_untold(self, builder):
        minimal, _ = builder.build_message(
            "hello", is_new_session=True, session_key=SESSION, minimal_context=True
        )
        full, _ = builder.build_message("hello", is_new_session=False, session_key=SESSION)

        assert _notes(minimal) == 0
        assert _notes(full) == 1


class TestWhatEachReaderGets:
    def test_a_bots_own_chat_gets_its_own_line(self, builder):
        note = turn_block(builder, SESSION, MATE_CONDUCTOR_AGENT, rebuilt=True)

        assert note == f"{AWS_ACCESS_HEADER} Your worker does AWS work. This chat mounts only " + (
            "Kiro Crew's own servers, so hand an AWS task to your worker.\n\n"
        )

    def test_a_bots_worker_is_an_ordinary_session(self, builder):
        note = turn_block(builder, SESSION, MATE_WORKER_AGENT, rebuilt=True)

        assert "What works for AWS in this chat." in note

    def test_a_sub_agent_gets_one_line(self):
        line = _owner().subagent_line()

        assert line.startswith(f"{AWS_ACCESS_HEADER} Run `aws` plainly.")
        assert line.endswith("\n\n")
        assert "\n" not in line.rstrip("\n")

    def test_the_bound_folder_sentence_rides_only_when_a_folder_is_bound(
        self, builder, monkeypatch
    ):
        plain = turn_block(builder, SESSION, "kirocrew", rebuilt=True)
        monkeypatch.setattr(_owner(), "_folders_bound", lambda: True)
        bound = turn_block(builder, SESSION, "kirocrew", rebuilt=True)

        assert "aws.project_profiles" not in plain
        assert "That is a name, not a credential" in bound
        assert bound.startswith(plain.rstrip("\n"))

    def test_an_unreadable_config_counts_as_no_bound_folder(self, monkeypatch):
        from kiro_crew.config import loader

        def _boom():
            raise OSError("config unreadable")

        monkeypatch.setattr(loader.KiroCrewConfig, "load", staticmethod(_boom))

        assert _owner()._folders_bound() is False


class TestAnOrdinaryChat:
    """A chat whose agent has ``aws_access`` gets the first steps; the tool's refusal says the rest."""

    @pytest.mark.parametrize(
        "agent", [None, "kirocrew", TEAM_LEAD, Path(WORKER_AGENT_FILENAME).stem, "my-own-agent"]
    )
    def test_gets_the_first_steps(self, builder, agent):
        _install(agent or "kirocrew")

        note = turn_block(builder, SESSION, agent, rebuilt=True, provider_type=PROVIDER_LABEL_KAS)

        assert note == _owner().chat_note()

    def test_an_agent_of_the_users_that_declares_no_server_gets_them_on_kas(self, builder):
        """KAS adds Kiro Crew's core server to it; a harness that adds none keeps the note."""
        _install("my-own-agent", tools=["fs_read"], mcpServers={})

        kas = turn_block(
            builder, SESSION, "my-own-agent", rebuilt=True, provider_type=PROVIDER_LABEL_KAS
        )
        other = turn_block(
            builder, SESSION, "my-own-agent", rebuilt=True, provider_type=PROVIDER_LABEL_OPENCODE
        )

        assert kas == _owner().chat_note()
        assert other == _owner().note_text()

    def test_the_first_steps_are_all_there(self):
        note = _owner().chat_note()

        assert note.startswith(f"{AWS_ACCESS_HEADER} What works for AWS in this chat.")
        assert note.endswith("\n\n") and "\n" not in note.rstrip("\n")
        steps = (
            "Run `aws` plainly first: it uses the owner's default setup.",
            dg.AWS_PROFILE_LINE,
            "do not conclude the host has no AWS access",
            dg.AWS_OWN_COMMAND_LINE,
            "Otherwise, or if that did not help, do not retry it or add a profile flag",
            "call Kiro Crew's `aws_access` tool once",
            "Its answer gives the words to put in front of each `aws` command in this chat.",
            "If it gives no access, say once which command you ran and what it answered.",
            dg.AWS_PROJECT_LOGIN_LINE,
        )
        places = [note.index(step) for step in steps]
        assert places == sorted(places)

    def test_what_only_a_refusal_needs_is_left_to_the_tool(self):
        note = _owner().chat_note()

        assert dg.AWS_TIER_LINE not in note and dg.AWS_HIDDEN_LINE not in note
        assert len(note.encode("utf-8")) <= _CHAT_NOTE_CEILING

    def test_the_bound_folder_sentence_rides_here_too(self, builder, monkeypatch):
        monkeypatch.setattr(_owner(), "_folders_bound", lambda: True)
        _install("kirocrew")

        note = turn_block(
            builder, SESSION, "kirocrew", rebuilt=True, provider_type=PROVIDER_LABEL_KAS
        )

        assert note == _owner().chat_note(bound_folders=True)
        assert "That is a name, not a credential" in note

    def test_a_built_first_message_carries_it(self, builder):
        """The builder hands the note its harness and the folder the agent is looked up in."""
        _install("kirocrew")

        first, _ = builder.build_message(
            "hello", is_new_session=True, session_key=SESSION, provider_type=PROVIDER_LABEL_KAS
        )

        assert _notes(first) == 1
        assert _owner().chat_note() in first


class TestAnAgentWithoutTheTool:
    """No refusal will explain the sandbox tiers to it, so its note does."""

    @pytest.mark.parametrize(
        "over",
        [
            {"tools": [], "mcpServers": {}},
            {"tools": [f"@{CORE}/memory_recall"]},
            {"excludedTools": [f"@{CORE}"]},
            {"excludedTools": [f"@{CORE}/aws_access"]},
            {"managedToolPolicy": {"excludeServers": [CORE]}},
            {"mcpServers": {CORE: {**_CORE_ENTRY, "disabled": True}}},
            {"mcpServers": {CORE: {**_CORE_ENTRY, "disabledTools": ["aws_access"]}}},
            # A harness that cannot leave out one tool leaves out the whole server.
            {"mcpServers": {CORE: {**_CORE_ENTRY, "disabledTools": ["spawn_run"]}}},
        ],
        ids=lambda over: json.dumps(over)[:60],
    )
    def test_its_spec_leaves_the_tool_out(self, builder, over):
        _install("my-own-agent", **over)

        note = turn_block(
            builder, SESSION, "my-own-agent", rebuilt=True, provider_type=PROVIDER_LABEL_KAS
        )

        assert note == _owner().note_text()

    @pytest.mark.parametrize("off", [{"disabled": True}, {"disabledTools": ["aws_access"]}])
    def test_the_users_mcp_settings_switch_it_off(self, builder, off):
        _install("kirocrew")
        settings = agent_mod._kiro_mcp_json()
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"mcpServers": {CORE: off}}), encoding="utf-8")

        note = turn_block(
            builder, SESSION, "kirocrew", rebuilt=True, provider_type=PROVIDER_LABEL_KAS
        )

        assert note == _owner().note_text()

    @pytest.mark.parametrize("label", [None, "", "a-harness-nobody-knows"])
    def test_an_unknown_harness_counts_as_without(self, builder, label):
        _install("kirocrew")

        note = turn_block(builder, SESSION, "kirocrew", rebuilt=True, provider_type=label)

        assert note == _owner().note_text()

    def test_a_remote_session_and_a_registry_count_as_without(self, builder, monkeypatch):
        _install("kirocrew")
        ask = {"rebuilt": True, "provider_type": PROVIDER_LABEL_KAS}
        assert turn_block(builder, SESSION, "kirocrew", **ask) == _owner().chat_note()

        with monkeypatch.context() as patch:
            patch.setattr(session_environment, "remote_workspace_for", lambda key: ("env", "/w"))
            assert turn_block(builder, SESSION, "kirocrew", **ask) == _owner().note_text()
        with monkeypatch.context() as patch:
            patch.setattr(agent_mod, "_mcp_registry_mode", lambda: True)
            assert turn_block(builder, SESSION, "kirocrew", **ask) == _owner().note_text()

    def test_a_spec_only_a_checkout_declares_counts_as_without(self, builder, tmp_path):
        """No harness starts the servers a cloned repository names without asking."""
        project = tmp_path / "checkout"
        _install("team-helper", folder=paths.project_agents_dir(project))

        note = turn_block(
            builder,
            SESSION,
            "team-helper",
            rebuilt=True,
            provider_type=PROVIDER_LABEL_KAS,
            project=str(project),
        )

        assert note == _owner().note_text()

    def test_a_bots_worker_is_read_with_its_bots_own_file(self, builder, monkeypatch):
        _install(MATE_WORKER_AGENT, folder=paths.mate_agents_dir())
        ask = {"rebuilt": True, "provider_type": PROVIDER_LABEL_KAS}
        off = {CORE: {**_CORE_ENTRY, "disabledTools": ["aws_access"]}}

        # No execution record names this session's Bot, so what it switched off is unknown.
        assert turn_block(builder, SESSION, MATE_WORKER_AGENT, **ask) == _owner().note_text()
        monkeypatch.setattr(mate_worker, "worker_session_spec", lambda base, key: base)
        assert turn_block(builder, SESSION, MATE_WORKER_AGENT, **ask) == _owner().chat_note()
        monkeypatch.setattr(
            mate_worker, "worker_session_spec", lambda base, key: {**base, "mcpServers": off}
        )
        assert turn_block(builder, SESSION, MATE_WORKER_AGENT, **ask) == _owner().note_text()


class TestBuiltTurn:
    def test_the_prompt_carries_the_note_once_and_books_it_as_its_own_block(self, builder):
        first, _ = builder.build_message("hello", is_new_session=True, session_key=SESSION)
        rollback_skill_bodies(builder, SESSION, landed=True)
        second, _ = builder.build_message("hello", is_new_session=False, session_key=SESSION)

        assert _notes(first) == 1
        assert _notes(second) == 0
        assert split_blocks(first).get("aws_access", 0) > 0


class TestASubAgentsSession:
    """A child's one line rides the note's rail, on a fresh session's first message only."""

    def test_its_fresh_session_gets_its_one_line_and_no_record(self, builder):
        line = turn_block(builder, CHILD, "kirocrew", rebuilt=True, child_window=True)

        assert line == _owner().subagent_line()
        assert builder._aws_access_told == {}

    def test_the_guest_agent_gets_none_there_either(self, builder):
        assert turn_block(builder, CHILD, "kirocrew-guest", child_window=True) == ""

    def test_child_aws_line_sits_on_the_rail_once(self, builder):
        first, _ = builder.build_message("the task", True, CHILD, interactive=False)
        resumed, _ = builder.build_message(
            "the task", True, "subagent:run-2", interactive=False, resumed=True
        )
        follow_up, _ = builder.build_message("next", False, CHILD, interactive=False)

        (line,) = [ln for ln in first.splitlines() if ln.startswith(AWS_ACCESS_HEADER)]
        assert f"{line}\n\n" == _owner().subagent_line()
        # In the turn's context, ahead of the request: the task is the parent's text alone.
        end_of_context = first.index("[END OF SESSION CONTEXT]")
        assert end_of_context < first.index(line) < first.index("[CURRENT USER REQUEST")
        assert split_blocks(first).get("aws_access", 0) > 0
        assert _notes(resumed) == 0
        assert _notes(follow_up) == 0


class TestADispatchOnlyConductor:
    """A conductor that never does a work item's work hands AWS work to a worker,
    whose own chat gets a chat's note; it is told that, and what to do itself."""

    @pytest.mark.parametrize("agent", sorted(DISPATCH_ONLY_CONDUCTORS))
    def test_gets_the_conductor_line(self, builder, agent):
        assert turn_block(builder, SESSION, agent, rebuilt=True) == _owner().conductor_note()

    def test_the_deprecated_ledger_alias_gets_it_too(self, builder):
        note = turn_block(builder, SESSION, "kirocrew-ledger-conductor", rebuilt=True)

        assert note == _owner().conductor_note()

    @pytest.mark.parametrize(("alias", "target"), sorted(CONDUCTOR_ALIASES.items()))
    def test_an_alias_is_told_what_its_conductor_is(self, alias, target):
        assert (alias in DISPATCH_ONLY_CONDUCTORS) is (target in DISPATCH_ONLY_CONDUCTORS)

    def test_the_line_keeps_the_rules_a_conductor_acts_on(self):
        line = _owner().conductor_note()

        assert line.startswith(f"{AWS_ACCESS_HEADER} AWS work is a work item: dispatch it,")
        assert line.endswith("\n\n")
        assert "\n" not in line.rstrip("\n")
        # An order its charter outranks, never an invitation to run what it forbids.
        assert "Where your charter lets you run `aws` yourself, run it plainly." in line
        assert dg.AWS_PROFILE_LINE in line
        assert dg.AWS_OWN_COMMAND_LINE in line
        assert "Otherwise, or if that did not help, do not retry it or add a profile flag" in line
        assert "do not conclude the host has no AWS access" in line
        assert "`aws_access`" in line
        assert dg.AWS_PROJECT_LOGIN_LINE in line

    def test_the_line_leaves_out_what_only_a_chat_running_aws_reads(self):
        line = _owner().conductor_note()

        for sentence in (
            dg.AWS_TIER_LINE,
            dg.AWS_HIDDEN_LINE,
            dg.AWS_HANDOUT_LINE,
            _owner()._BOUND_LINE.strip(),
        ):
            assert sentence not in line, sentence[:60]

    def test_the_line_fits_its_budget(self):
        line = _owner().conductor_note()

        assert len(line.encode("utf-8")) <= _CONDUCTOR_LINE_CEILING
        # Shorter than the note it replaces, whatever that note grows or loses.
        assert len(line) < len(_owner().chat_note())

    def test_a_bound_folder_does_not_change_it(self, builder, monkeypatch):
        monkeypatch.setattr(_owner(), "_folders_bound", lambda: True)

        note = turn_block(builder, SESSION, GOAL_CONDUCTOR, rebuilt=True)

        assert note == _owner().conductor_note()

    def test_it_is_told_once_per_context_window(self, builder):
        first = turn_block(builder, SESSION, GOAL_CONDUCTOR, rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=True)

        assert turn_block(builder, SESSION, GOAL_CONDUCTOR) == ""
        assert turn_block(builder, SESSION, GOAL_CONDUCTOR, rebuilt=True) == first

    def test_a_turn_that_did_not_land_is_told_again(self, builder):
        first = turn_block(builder, SESSION, GOAL_CONDUCTOR, rebuilt=True)
        rollback_skill_bodies(builder, SESSION, landed=False)

        assert turn_block(builder, SESSION, GOAL_CONDUCTOR) == first

    @pytest.mark.parametrize(
        "agent",
        [
            Path(AGENT_FILENAME).stem,
            TEAM_LEAD,
            Path(WORKER_AGENT_FILENAME).stem,
            MATE_WORKER_AGENT,
            "my-own-agent",
        ],
    )
    def test_no_other_agent_gets_it(self, builder, agent):
        assert turn_block(builder, SESSION, agent, rebuilt=True) == _owner().note_text()


class TestTheSetFollowsTheCharters:
    """Who gets the conductor line is read from what each charter says it does."""

    @pytest.mark.parametrize("agent", sorted(CONDUCTOR_TEMPLATES))
    def test_a_conductor_is_dispatch_only_when_its_charter_says_so(self, agent):
        says = any(sentence in _charter(agent) for sentence in _DOES_NO_WORK)

        assert (agent in DISPATCH_ONLY_CONDUCTORS) is says

    def test_the_team_lead_does_a_small_item_itself(self):
        assert "do it yourself only when it fits one turn" in _charter(TEAM_LEAD)
        assert TEAM_LEAD not in DISPATCH_ONLY_CONDUCTORS

    def test_every_dispatch_only_conductor_is_a_shipped_conductor(self):
        assert DISPATCH_ONLY_CONDUCTORS <= CONDUCTOR_TEMPLATES


class TestTheOwnersOwnCredentialCommand:
    """Where the owner's AWS files are visible, nothing tells an agent to refuse the owner's command.

    The command that refreshes missing or expired credentials is the owner's own,
    and running it in a shell that sees their files works. Every surface that says
    what to do after a failed lookup says so before Kiro Crew's route, and none
    names a command: which one the owner uses is theirs.
    """

    @staticmethod
    def _surfaces() -> dict[str, str]:
        return {
            "chat note": _owner().chat_note(),
            "whole note": _owner().note_text(),
            "conductor line": _owner().conductor_note(),
            "sub-agent line": _owner().subagent_line(),
            "refusal": dg.REMEDIATION[dg.DENY_CLASS_AWS_CREDENTIAL],
        }

    def test_every_surface_lets_it_run_before_kiro_crews_route(self):
        for label, text in self._surfaces().items():
            flat = " ".join(text.split())
            assert dg.AWS_OWN_COMMAND_LINE in flat, label
            assert flat.index(dg.AWS_OWN_COMMAND_LINE) < flat.index("`aws_access`"), label

    def test_visibility_does_not_follow_from_the_standard_tier(self):
        assert "standard" not in dg.AWS_OWN_COMMAND_LINE

    def test_subagent_leaves_interactive_sign_in_to_the_owner(self):
        assert (
            f"{dg.AWS_OWN_COMMAND_LINE} Leave any refresh or sign-in that needs the owner's code "
            "or a browser to the owner: do not start it, and say so once in your result."
        ) in _owner().subagent_line()

    def test_no_surface_names_a_credential_command(self):
        named = re.compile(r"credential command[^.]*\(?such as `", re.IGNORECASE)
        for label, text in self._surfaces().items():
            assert named.search(" ".join(text.split())) is None, label
