"""Claude's file tools ask Crew before they touch a host credential path.

The standard sandbox tier leaves the host's credential leaves visible and relies on
the sensitive-path floor at Crew's gate, which sees only a call Claude asks about. A
call Claude approves on its own (the ``auto`` classifier, an allow rule, the read-only
auto-allow inside the work dir) never reaches it. A ``permissions.ask`` rule for the
file tools on each :func:`~kiro_crew.security.sandbox_credential_targets` entry sends
such a call to the gate. These tests pin where those rules ride: every seed, beside
the scheduler rules; the exclusion path's inline settings; and the session envelope of
a session whose seed Crew does not govern, but never a zero-tool envelope or a Side
Chat's, which carries deny rules for those paths instead. Settings that would pass the
command-line budget go without Crew's copies, a sibling Crew seed's included, and a
target set that cannot be built starts the session without them; each logs one
warning. The budget counts the bytes the frame sends, a lone surrogate included.

The target set is replaced by a fake one; no test reads the real home.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client, _seed, _settings

from kiro_crew import model_registry as mr
from kiro_crew import platform_compat
from kiro_crew.acp import claude_spawn_asks
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import client_claude_file_asks, client_claude_seed, client_claude_session
from kiro_crew.acp.transport_errors import AcpToolGateUnroutable
from kiro_crew.acp.transport_framing import _repair_lone_surrogates

_SCHEDULER_TOOLS = ["CronCreate", "CronDelete", "ScheduleWakeup"]
#: The shell, file-write and web-fetch asks every session that did not request
#: Claude's ``auto`` mode carries after them (``_CLAUDE_GATE_ASK_RULES``).
_GATE_ASKS = ["Bash", "Edit", "MultiEdit", "NotebookEdit", "Write", "WebFetch"]
_CREW_ASKS = [*_SCHEDULER_TOOLS, *_GATE_ASKS]
_FAKE_TARGETS = ("/fake-home/.aws", "/fake-home/.ssh")
_CREDENTIAL_ASKS = [
    "Read(//fake-home/.aws)",
    "Read(//fake-home/.aws/**)",
    "Read(//fake-home/.ssh)",
    "Read(//fake-home/.ssh/**)",
    "Edit(//fake-home/.aws)",
    "Edit(//fake-home/.aws/**)",
    "Edit(//fake-home/.ssh)",
    "Edit(//fake-home/.ssh/**)",
]
_BUILD_WARNING = "credential-path ask rules of a claude session could not be built"
_BUDGET_WARNING = "too long for the command line"
_CREDENTIAL_BUDGET_WARNING = "the credential-path ask rules would make"
_REFUSAL = "too long for the command line with Crew's credential-path ask rules"


@pytest.fixture(autouse=True)
def _fake_targets(_floor_monkeypatch):
    """A fixed credential target set and a cold model cache, so the payload is exact."""
    _floor_monkeypatch.setattr(
        client_mod, "credential_rule_targets", lambda **_: _FAKE_TARGETS, raising=False
    )
    # The write-protected asks have their own tests (test_claude_write_protected_ask_rules).
    _floor_monkeypatch.setattr(client_claude_file_asks, "_claude_write_ask_rules", lambda: ())
    # The session's one read builds both sets: the rules above, no row cut first.
    _floor_monkeypatch.setattr(
        client_claude_file_asks,
        "_claude_write_ask_rule_sets",
        lambda: (client_claude_file_asks._claude_write_ask_rules(), frozenset()),
    )
    _floor_monkeypatch.setattr(mr, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(
        client_claude_seed, "other_sources_define_available_models", lambda *a, **k: False
    )


def _seeded(client) -> None:
    """Run the session's seed step, as every launch path does before ``session/new``."""
    asyncio.run(client._seed_session_settings())


def _project_owned(tmp_path, payload: dict) -> None:
    """A project's OWN ``.claude/settings.local.json``, written before Crew runs."""
    path = _settings(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _declined(tmp_path):
    """A session whose seed Crew neither writes nor governs: the project owns the
    file and the adapter is too old for the exclusion, so only the envelope is left."""
    _project_owned(tmp_path, {"permissions": {}})
    client = _client(tmp_path)
    client._claude_adapter_disk_version = "0.83.0"
    return client


def _resave_seed(tmp_path) -> None:
    """Crew's seed, saved again the way Claude Code does: permission keys reordered, an
    allow rule and a project MCP server choice added."""
    owner = _client(tmp_path)
    _seeded(owner)
    owner.release_settings_seed_claim()
    seed = _seed(tmp_path)
    seed["permissions"] = dict(reversed(list(seed["permissions"].items())))
    seed["permissions"]["allow"] = ["Bash(ls:*)"]
    seed["disabledMcpjsonServers"] = ["project-server"]
    _settings(tmp_path).write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")


def _envelope_ask(client) -> list[str]:
    options = client._claude_session_meta()["claudeCode"]["options"]
    return ((options.get("settings") or {}).get("permissions") or {}).get("ask") or []


def _logged(caplog, text: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if text in r.getMessage()]


class TestCredentialAskRules:
    @pytest.mark.parametrize("mode", [None, "auto"])
    def test_every_seed_carries_them_beside_the_scheduler_rules(self, tmp_path, mode):
        client = _client(tmp_path, permission_mode=mode)
        _seeded(client)

        crew_asks = _SCHEDULER_TOOLS if mode == "auto" else _CREW_ASKS
        assert client._claude_settings_authored is True
        assert _seed(tmp_path)["permissions"]["ask"] == [*crew_asks, *_CREDENTIAL_ASKS]
        # The seed carries them, so the envelope does not lengthen the command line.
        assert _envelope_ask(client) == crew_asks

    def test_a_session_whose_seed_crew_does_not_govern_gets_them_in_its_envelope(self, tmp_path):
        client = _declined(tmp_path)
        _seeded(client)

        assert client._claude_settings_authored is False
        assert client._claude_local_settings_excluded is False
        assert _envelope_ask(client) == [*_CREW_ASKS, *_CREDENTIAL_ASKS]

    def test_the_exclusion_path_carries_them_inline(self, tmp_path):
        _project_owned(tmp_path, {"permissions": {"ask": ["Bash(git push:*)"]}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        _seeded(client)

        assert client._claude_local_settings_excluded is True
        assert _envelope_ask(client) == [*_CREW_ASKS, *_CREDENTIAL_ASKS, "Bash(git push:*)"]

    def test_a_zero_tool_envelope_carries_none(self, tmp_path):
        client = _declined(tmp_path)
        _seeded(client)
        client._spec_zero_tools = True

        assert not set(_envelope_ask(client)) & set(_CREDENTIAL_ASKS)

    def test_a_side_chat_seeds_them_but_its_envelope_carries_only_its_deny_rules(self, tmp_path):
        client = _client(tmp_path, side_read_only=True)
        _seeded(client)
        asyncio.run(client._prepare_claude_side_read_denies())

        # The same seed as a sibling session's, so the two can share one file.
        assert _seed(tmp_path)["permissions"]["ask"] == [*_CREW_ASKS, *_CREDENTIAL_ASKS]
        options = client._claude_session_meta()["claudeCode"]["options"]
        permissions = options["settings"]["permissions"]
        assert permissions["ask"] == list(client_mod._CLAUDE_SIDE_READ_ONLY_ASK_RULES)
        assert permissions["deny"] == [
            rule for rule in _CREDENTIAL_ASKS if rule.startswith("Read(")
        ]

    def test_a_side_chat_on_the_exclusion_path_carries_its_deny_rules_inline(self, tmp_path):
        _project_owned(tmp_path, {"permissions": {"ask": ["Bash(git push:*)"]}})
        client = _client(tmp_path, side_read_only=True)
        client._claude_adapter_disk_version = "0.84.0"
        _seeded(client)
        asyncio.run(client._prepare_claude_side_read_denies())

        assert client._claude_local_settings_excluded is True
        options = client._claude_session_meta()["claudeCode"]["options"]
        permissions = options["settings"]["permissions"]
        assert permissions["ask"] == [
            *_CREW_ASKS,
            "Bash(git push:*)",
            *(r for r in client_mod._CLAUDE_SIDE_READ_ONLY_ASK_RULES if r not in _CREW_ASKS),
        ]
        assert permissions["deny"] == [
            rule for rule in _CREDENTIAL_ASKS if rule.startswith("Read(")
        ]

    def test_settings_over_the_command_line_budget_go_without_them(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        client = _declined(tmp_path)
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            ask = _envelope_ask(client)

        assert ask == _CREW_ASKS
        assert len(_logged(caplog, _BUDGET_WARNING)) == 1

    @pytest.mark.parametrize("path", ["declined", "excluded"])
    @pytest.mark.parametrize(
        "arm, budget",
        # Windows' budget is below the credential set itself, so the platform is what
        # cuts it and the session starts as before. Off Windows the set fits alone, so
        # what pushes it out is the rest of the settings, and the session refuses.
        [("windows", 230), ("posix", 400)],
    )
    def test_asks_that_fit_alone_are_never_cut_for_other_rules(
        self, tmp_path, monkeypatch, caplog, path, arm, budget
    ):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", budget)
        padding = [f"Read(//project/secret-{n}/**)" for n in range(20)]
        if path == "declined":
            client = _declined(tmp_path)
            # Crew's own envelope rules are what lengthen an ungoverned session's options.
            monkeypatch.setattr(
                claude_spawn_asks, "claude_spawn_ask_rules", lambda *a, **k: padding
            )
        else:
            _project_owned(tmp_path, {"permissions": {"ask": padding}})
            client = _client(tmp_path)
            client._claude_adapter_disk_version = "0.84.0"
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            if arm == "windows":
                ask = _envelope_ask(client)
                assert not set(_CREDENTIAL_ASKS) & set(ask)
                assert set(padding) <= set(ask)
                assert len(_logged(caplog, _CREDENTIAL_BUDGET_WARNING)) == 1
            else:
                with pytest.raises(client_mod.AcpError, match=_REFUSAL):
                    client._claude_session_meta()
                assert not _logged(caplog, _CREDENTIAL_BUDGET_WARNING)

    @pytest.mark.parametrize(
        "case",
        ["zero-tools", "mcp-only", "kept", "kept-envelope", "stdin-refused", "shared-old"],
    )
    def test_it_refuses_only_where_file_tools_lose_an_ask(
        self, tmp_path, monkeypatch, caplog, case
    ):
        """A session with no tools, or whose project file keeps every ask, starts as
        before: the first warns that its options go without them, the second keeps them
        all as the folder's rules and logs nothing. One that cannot take stdin on a new
        adapter is not told to upgrade."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 400)
        padding = [f"Read(//project/secret-{n}/**)" for n in range(20)]
        if case == "kept":
            padding = [*padding[:4], *_CREDENTIAL_ASKS]
            monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 300)
        if case == "kept-envelope":
            # Rules the envelope already carries before Crew's own file asks.
            padding = [*padding[:4], *_CREDENTIAL_ASKS]
            monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 300)
            monkeypatch.setattr(
                claude_spawn_asks, "claude_spawn_ask_rules", lambda *a, **k: padding
            )
            client = _declined(tmp_path)
        else:
            _project_owned(tmp_path, {"permissions": {"ask": padding}})
            client = _client(tmp_path)
            client._claude_adapter_disk_version = "0.84.0"
        if case == "zero-tools":
            client._spec_zero_tools = True
        if case == "mcp-only":
            # A named agent that grants only an MCP server mounts no file built-in.
            client._claude_worker_builtin_tools = ("ToolSearch",)
        if case == "stdin-refused":
            client._claude_adapter_disk_version = "0.115.0"
            client._claude_settings_in_flag = True
        if case == "shared-old":
            # The shared runtime keeps the flag on every adapter version.
            client._claude_restarts_on_stdin_refusal = False
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            if case in ("stdin-refused", "shared-old"):
                with pytest.raises(AcpToolGateUnroutable, match=_REFUSAL) as refused:
                    client._claude_session_meta()
                assert "upgrade" not in str(refused.value).lower()
                assert refused.value.transient is False and refused.value.user_worded is True
                return
            options = client._claude_session_meta()["claudeCode"]["options"]
        ask = ((options.get("settings") or {}).get("permissions") or {}).get("ask") or []
        assert set(padding) <= set(ask)
        warned = 0 if case in ("kept", "kept-envelope") else 1
        assert len(_logged(caplog, _CREDENTIAL_BUDGET_WARNING)) == warned

    def test_a_read_only_agent_keeps_the_read_asks_its_tools_use(self, tmp_path, monkeypatch):
        """A named agent that mounts only Read and Glob: past the budget its Edit asks,
        which no tool of its uses, go first, and its Read asks stay."""
        _project_owned(tmp_path, {"permissions": {"ask": ["Bash(git push:*)"]}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        client._claude_worker_builtin_tools = ("Read", "Glob", "ToolSearch")
        read_asks = [rule for rule in _CREDENTIAL_ASKS if rule.startswith("Read(")]

        def fits(settings):
            asked = (settings.get("permissions") or {}).get("ask") or []
            return not any(rule.startswith("Edit(//fake-home") for rule in asked)

        monkeypatch.setattr(client_claude_session, "_fits_credential_ask_argv_budget", fits)
        _seeded(client)
        ask = _envelope_ask(client)

        assert set(read_asks) <= set(ask)
        assert "Bash(git push:*)" in ask
        assert not [rule for rule in ask if rule.startswith("Edit(//fake-home")]

    def test_a_read_only_agent_whose_project_asks_every_read_starts(self, tmp_path, monkeypatch):
        """The project asks before every Read and Glob call, which is all this agent
        mounts, so Crew's credential asks protect nothing more and give way to it."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 400)
        padding = ["Read", "Glob", *(f"Read(//project/secret-{n}/**)" for n in range(10))]
        _project_owned(tmp_path, {"permissions": {"ask": padding}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        client._claude_worker_builtin_tools = ("Read", "Glob", "ToolSearch")
        _seeded(client)

        assert set(padding) <= set(_envelope_ask(client))

    def test_a_read_only_agent_refuses_when_its_read_asks_fit_alone(self, tmp_path, monkeypatch):
        """Its Edit asks protect nothing it mounts, so only the Read asks are measured:
        they fit alone, and the project's rules are what push them out."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        padding = [f"Read(//project/secret-{n}/**)" for n in range(20)]
        _project_owned(tmp_path, {"permissions": {"ask": padding}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        client._claude_worker_builtin_tools = ("Read", "Glob", "ToolSearch")
        _seeded(client)

        with pytest.raises(client_mod.AcpError, match=_REFUSAL):
            client._claude_session_meta()

    def test_a_project_that_denies_every_mounted_read_starts(self, tmp_path, monkeypatch):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 400)
        padding = [f"Read(//project/secret-{n}/**)" for n in range(10)]
        _project_owned(tmp_path, {"permissions": {"deny": ["Read", "Glob"], "ask": padding}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        client._claude_worker_builtin_tools = ("Read", "Glob", "ToolSearch")
        _seeded(client)

        assert set(padding) <= set(_envelope_ask(client))

    def test_a_held_files_asks_cover_though_crew_adds_the_same(self, tmp_path, monkeypatch):
        """A held file asks before every edit tool, as Crew's gate asks do: those of
        the held file still count, so the session starts."""
        from types import SimpleNamespace

        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 400)
        padding = [f"Read(//project/secret-{n}/**)" for n in range(10)]
        held = ["Read", "Glob", "Edit", "Write", *padding]
        client = _declined(tmp_path)
        client._claude_worker_builtin_tools = ("Read", "Glob", "Edit", "Write")
        _seeded(client)
        client._claude_project_settings_hold = SimpleNamespace(
            tiers=("project",),
            setting_sources=lambda: ["user"],
            restrictions=tuple(("ask", rule) for rule in held),
            switches=(),
        )

        assert set(held) <= set(_envelope_ask(client))

    def test_over_stdin_the_budget_drops_none_of_them(self, tmp_path, monkeypatch, caplog):
        """On claude-agent-acp 0.114.0 and newer the settings go over stdin, which
        has no argument-length limit, so an exclusion past the budget keeps every ask."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        _project_owned(tmp_path, {"permissions": {"ask": ["Bash(git push:*)"]}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.115.0"
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            options = client._claude_session_meta()["claudeCode"]["options"]

        assert options["settingsDelivery"] == "initialize"
        ask = options["settings"]["permissions"]["ask"]
        assert set(_CREDENTIAL_ASKS) <= set(ask) and "Bash(git push:*)" in ask
        assert not _logged(caplog, _BUDGET_WARNING)

    def test_a_seed_cut_before_the_handshake_picked_stdin_keeps_every_ask(
        self, tmp_path, monkeypatch, caplog
    ):
        """A wrapper's adapter upgraded past 0.114.0 under a running gateway: the seed
        reads the last handshake's 0.113.0, the new handshake picks stdin, and the
        envelope still carries the credential-path and write-protected asks."""
        write_asks = ("Edit(//fake-home/.kiro/crew/config.json)",)
        monkeypatch.setattr(client_claude_file_asks, "_claude_write_ask_rules", lambda: write_asks)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        _project_owned(tmp_path, {"permissions": {"ask": ["Bash(git push:*)"]}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.113.0"
        _seeded(client)
        assert client._claude_local_settings_excluded is True
        client._agent_version_read, client._agent_version = True, "0.115.0"
        with caplog.at_level(logging.WARNING):
            options = client._claude_session_meta()["claudeCode"]["options"]

        assert options["settingsDelivery"] == "initialize"
        ask = options["settings"]["permissions"]["ask"]
        assert {*_CREDENTIAL_ASKS, *write_asks, "Bash(git push:*)"} <= set(ask)
        assert not _logged(caplog, _BUDGET_WARNING)

    def test_the_budget_counts_a_lone_surrogate_as_the_frame_sends_it(self, monkeypatch):
        settings = {"disabledMcpjsonServers": ["ordinary", chr(0xD800)]}
        sent = json.dumps(
            _repair_lone_surrogates(settings), ensure_ascii=False, separators=(",", ":")
        )
        size = len(sent.encode("utf-8"))
        for budget, fits in ((size, True), (size - 1, False)):
            monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", budget)
            assert client_claude_session._fits_credential_ask_argv_budget(settings) is fits

    def test_an_exclusion_over_the_budget_keeps_the_project_rules(
        self, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        _project_owned(
            tmp_path, {"permissions": {"ask": ["Bash(git push:*)", _CREDENTIAL_ASKS[0]]}}
        )
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        with caplog.at_level(logging.WARNING):
            _seeded(client)

        assert client._claude_local_settings_excluded is True
        assert _envelope_ask(client) == [*_CREW_ASKS, _CREDENTIAL_ASKS[0], "Bash(git push:*)"]
        assert len(_logged(caplog, _BUDGET_WARNING)) == 1

    def test_project_rules_past_the_budget_keep_the_tools_until_stdin_is_refused(
        self, tmp_path, monkeypatch, caplog
    ):
        """Past the budget whatever Crew leaves out, the exclusion and the tools stay,
        as on any folder. In the flag (an adapter below 0.114.0) the project's rules
        would push out Crew's credential-path asks, which fit alone, so the envelope
        refuses rather than start without them."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 400)
        project_asks = [f"Read(//project/secret-{n}/**)" for n in range(20)]
        _project_owned(tmp_path, {"permissions": {"ask": project_asks}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        with caplog.at_level(logging.WARNING):
            _seeded(client)

        assert client._claude_local_settings_excluded is True
        assert client._claude_rules_past_budget is True
        assert client._claude_tools_withheld_reason is None
        assert not _logged(caplog, "too long to pass to Claude Code")
        with pytest.raises(client_mod.AcpError, match=_REFUSAL):
            client._claude_session_meta()
        # Over stdin every rule goes, the project's and Crew's.
        client._claude_adapter_disk_version = "0.115.0"
        assert {*project_asks, *_CREDENTIAL_ASKS} <= set(_envelope_ask(client))

    def test_project_rules_past_the_budget_keep_the_project_file_in_once_refused(
        self, tmp_path, monkeypatch, caplog
    ):
        """After a launcher that adds its own ``--settings`` refused them over stdin,
        the file loads as it is, the settings fit the command line and the tools say
        why."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 400)
        project_asks = [f"Read(//project/secret-{n}/**)" for n in range(20)]
        _project_owned(tmp_path, {"permissions": {"ask": project_asks}})
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        client._claude_stdin_settings_refused = True
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            options = client._claude_session_meta()["claudeCode"]["options"]

        assert client._claude_local_settings_excluded is False
        assert not set(project_asks) & set(_envelope_ask(client))
        assert options["settingsDelivery"] == "argv"
        assert client._claude_tools_withheld_reason == (
            client_claude_session._CLAUDE_WITHHELD_RULES_TOO_LONG
        )
        assert len(_logged(caplog, "too long to pass to Claude Code")) == 1
        assert not _logged(caplog, "leaving it untouched and out of this session")

    def test_an_oversized_unowned_file_that_grants_is_left_out_with_the_tools_kept(
        self, tmp_path, monkeypatch
    ):
        """Even after a stdin refusal, the folder's settings hold would carry the same
        long rules inline, so the exclusion is taken: Crew's tools stay and the file's
        allows never load.

        ``tmp_path`` is outside any git repository, so a local file's ``allow`` grants.
        """
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 400)
        project_asks = [f"Read(//project/secret-{n}/**)" for n in range(20)]
        _project_owned(tmp_path, {"permissions": {"allow": ["Bash(rm:*)"], "ask": project_asks}})
        # The session already sends settings in the flag, so the argv budget applies.
        client = _client(tmp_path)
        client._claude_settings_in_flag = True
        client._claude_adapter_disk_version = "0.114.0"
        client._claude_stdin_settings_refused = True
        _seeded(client)
        asyncio.run(client._prepare_claude_held_asks())

        assert client._claude_local_settings_excluded is True
        assert not getattr(client, "_claude_tools_withheld_reason", None)
        # Its long rules would push out Crew's credential-path asks, which fit alone.
        with pytest.raises(client_mod.AcpError, match=_REFUSAL):
            client._claude_session_meta()
        # Without them (a build that failed), the file still loads none of its allows.
        client._claude_credential_asks = ()
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert "local" not in options["settingSources"]
        carried = (options.get("settings") or {}).get("permissions") or {}
        assert "Bash(rm:*)" not in (carried.get("allow") or [])
        assert set(project_asks) <= set(carried.get("ask") or [])

    def test_a_sibling_crew_seeds_copy_goes_over_the_budget_and_the_reread_passes(
        self, tmp_path, monkeypatch, caplog
    ):
        # A sibling's seed with other permissions cannot be shared, so this session
        # leaves it out; the credential asks it carries are Crew's, not the project's.
        owner = _client(tmp_path, permission_mode="default")
        _seeded(owner)
        assert _seed(tmp_path)["permissions"]["ask"] == [*_CREW_ASKS, *_CREDENTIAL_ASKS]
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 120)
        sibling = _client(tmp_path, permission_mode="auto")
        sibling._claude_adapter_disk_version = "0.84.0"
        with caplog.at_level(logging.WARNING):
            _seeded(sibling)
            ask = _envelope_ask(sibling)

        assert sibling._claude_local_settings_excluded is True
        assert ask == _CREW_ASKS
        assert len(_logged(caplog, _BUDGET_WARNING)) == 1
        # The pre-prompt re-read reads the sibling's seed the same way, so it does
        # not stop the session for the rules the budget left out.
        asyncio.run(sibling._verify_claude_project_denies_unchanged())

    def test_a_crew_seed_claude_code_rewrote_keeps_crews_copy_out_of_the_project_rules(
        self, tmp_path, monkeypatch, caplog
    ):
        """Claude Code rewrites the seed when it saves a choice there, such as a project
        MCP server turned off or a tool allowed, so its bytes differ from the record and it reads as the
        project's. The rules equal to the session's own are still Crew's copy: past
        the argument limit, where carrying them fails the spawn, the budget leaves them
        out and the settings fit the command line.
        """
        # Paths long enough that the Read asks alone pass the budget: the copy carries
        # the bare edit asks, so only those are needed.
        long_targets = tuple(f"{t}-{'x' * 40}" for t in _FAKE_TARGETS)
        monkeypatch.setattr(client_mod, "credential_rule_targets", lambda **_: long_targets)
        _resave_seed(tmp_path)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_SETTINGS_ARG_LIMIT", 200)
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            options = client._claude_session_meta()["claudeCode"]["options"]

        assert client._claude_local_settings_excluded is True
        assert options["settings"]["permissions"]["ask"] == _CREW_ASKS
        assert client._claude_rules_past_budget is False
        assert options["settingsDelivery"] == "argv"
        assert len(_logged(caplog, _CREDENTIAL_BUDGET_WARNING)) == 1
        asyncio.run(client._verify_claude_project_denies_unchanged())

    def test_a_crew_seed_claude_code_rewrote_keeps_its_credential_asks_within_the_arg_limit(
        self, tmp_path, monkeypatch
    ):
        """Past the budget but within the argument limit, the spawn takes a resaved
        seed's copy of the session's own asks, so it stays: the file's credential reads
        still reach Crew's sensitive-path check."""
        _resave_seed(tmp_path)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        _seeded(client)

        assert client._claude_local_settings_excluded is True
        assert client._claude_rules_past_budget is True
        assert set(_CREDENTIAL_ASKS) <= set(_envelope_ask(client))
        asyncio.run(client._verify_claude_project_denies_unchanged())

    @pytest.mark.skipif(not platform_compat.IS_LINUX, reason="Linux's argument limit")
    def test_a_resaved_seed_of_real_size_keeps_its_credential_asks_on_the_command_line(
        self, tmp_path, monkeypatch
    ):
        """The same at the real limits: settings between the budget and Linux's
        131,071-byte argument limit keep every credential ask."""
        targets = tuple(f"/fake-home/{'d' * 56}{i:04}" for i in range(375))
        monkeypatch.setattr(client_mod, "credential_rule_targets", lambda **_: targets)
        _resave_seed(tmp_path)
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        _seeded(client)
        size = len(json.dumps(client._claude_inline_settings, separators=(",", ":")))

        assert client_claude_session._CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET < size <= 131_071
        assert client._claude_local_settings_excluded is True
        assert set(client._claude_credential_asks) <= set(_envelope_ask(client))

    @pytest.mark.parametrize(
        ("page", "limit"), [(4096, 131_071), (16_384, 524_287), (65_536, 2_097_151)]
    )
    def test_the_linux_argument_limit_is_32_pages(self, monkeypatch, page, limit):
        monkeypatch.setattr(client_claude_session.os, "sysconf", lambda _name: page, raising=False)
        assert client_claude_session._linux_arg_limit() == limit

    def test_an_unreadable_page_size_keeps_the_4_kib_page_limit(self, monkeypatch):
        def unreadable(_name):
            raise ValueError("SC_PAGESIZE")

        monkeypatch.setattr(client_claude_session.os, "sysconf", unreadable, raising=False)
        assert client_claude_session._linux_arg_limit() == 131_071

    @pytest.mark.parametrize("windows", [True, False])
    def test_a_resaved_seed_is_measured_in_utf_16_on_windows(self, tmp_path, monkeypatch, windows):
        """Windows' limit counts UTF-16 code units: settings whose non-ASCII paths fit it
        in code units but not in UTF-8 bytes keep the copy of the asks there only."""
        targets = ("/fake-home/\u043a\u043b\u044e\u0447\u0438", "/fake-home/\u79d8\u5bc6")
        monkeypatch.setattr(client_mod, "credential_rule_targets", lambda **_: targets)
        _resave_seed(tmp_path)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 120)
        measured = []
        kept = client_claude_session._resaved_seed_asks_kept

        def measuring(client, path, inline):
            measured.append(json.dumps(inline, ensure_ascii=False, separators=(",", ":")))
            return kept(client, path, inline)

        monkeypatch.setattr(client_claude_session, "_resaved_seed_asks_kept", measuring)
        probe = _client(tmp_path)
        probe._claude_adapter_disk_version = "0.84.0"
        _seeded(probe)
        assert len(measured[0]) < len(measured[0].encode("utf-8"))
        monkeypatch.setattr(client_claude_session, "_CLAUDE_SETTINGS_ARG_LIMIT", len(measured[0]))
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        _seeded(client)

        assert (f"Read(/{targets[0]})" in _envelope_ask(client)) is windows

    def test_a_crew_seed_its_owner_edited_keeps_its_rules_the_projects(self, tmp_path, monkeypatch):
        """An owner who edits a seed in place makes its rules theirs, Crew's included:
        past the budget they all still ride, and none is left out."""
        owner = _client(tmp_path)
        _seeded(owner)
        owner.release_settings_seed_claim()
        seed = _seed(tmp_path)
        seed["permissions"]["ask"].append("Bash(git push:*)")
        seed["disabledMcpjsonServers"] = ["project-server"]
        _settings(tmp_path).write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        _seeded(client)

        assert client._claude_local_settings_excluded is True
        assert client._claude_rules_past_budget is True
        assert {*_CREDENTIAL_ASKS, "Bash(git push:*)"} <= set(_envelope_ask(client))

    def test_a_crew_seed_holding_a_lone_surrogate_keeps_its_rules_the_projects(
        self, tmp_path, monkeypatch
    ):
        """An escaped lone surrogate parses but cannot encode, so the resave proof
        fails instead of raising: the start and the pre-prompt re-read go on, with
        every rule the project's."""
        owner = _client(tmp_path)
        _seeded(owner)
        owner.release_settings_seed_claim()
        seed = _seed(tmp_path)
        seed["availableModels"] = ["\ud800"]
        seed["disabledMcpjsonServers"] = ["project-server"]
        _settings(tmp_path).write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.84.0"
        _seeded(client)

        assert client._claude_local_settings_excluded is True
        assert client._claude_rules_past_budget is True
        assert set(_CREDENTIAL_ASKS) <= set(_envelope_ask(client))
        asyncio.run(client._verify_claude_project_denies_unchanged())

    def test_a_target_set_that_cannot_be_built_starts_without_them(
        self, tmp_path, monkeypatch, caplog
    ):
        def _unresolvable(**_):
            raise OSError("the home root cannot be resolved")

        monkeypatch.setattr(client_mod, "credential_rule_targets", _unresolvable)
        client = _declined(tmp_path)
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            ask = _envelope_ask(client)
        (tmp_path / "own").mkdir()
        own = _client(tmp_path / "own")
        with caplog.at_level(logging.WARNING):
            _seeded(own)

        assert ask == _CREW_ASKS
        assert _seed(tmp_path / "own")["permissions"]["ask"] == _CREW_ASKS
        # One warning per session that starts without them.
        assert len(_logged(caplog, _BUILD_WARNING)) == 2

    def test_a_partial_target_set_keeps_its_rules_and_counts_as_incomplete(
        self, tmp_path, monkeypatch
    ):
        """Git's home did not resolve: the rules built stay, and the set is not whole."""

        def _partial(*, complete=None):
            if complete is not None:
                complete.append(False)
            return _FAKE_TARGETS

        monkeypatch.setattr(client_mod, "credential_rule_targets", _partial)
        client = _client(tmp_path)
        asyncio.run(client_claude_session._prepare_claude_credential_asks(client))
        assert client._claude_credential_asks
        assert client._claude_file_asks_incomplete is True
        with pytest.raises(RuntimeError):
            client_claude_session._claude_side_read_deny_rules()


_STDIN_REFUSAL = (
    "Internal error: Error: --initialize-fields=settings cannot be used with --settings."
)
#: A Claude Code older than 2.1.328, as claude-agent-acp 0.115.0 keeps its text.
_OLD_CLI_REFUSAL = (
    "Internal error: The Claude Code is too old. "
    "error: unknown option '--initialize-fields=settings'"
)


def _start_with(client, monkeypatch, failures):
    """Run the Claude client's ``ensure_ready`` over a start that fails *failures* first."""
    from kiro_crew.acp import client_claude_mode_seams

    calls = []

    async def _start(_client):
        calls.append(_client._claude_stdin_settings_refused)
        if failures:
            raise failures.pop(0)

    monkeypatch.setattr(client_claude_mode_seams._client_start, "ensure_ready", _start)
    monkeypatch.setattr(client, "_restore_claude_asking_mode_if_due", lambda: asyncio.sleep(0))
    asyncio.run(client_claude_mode_seams.ensure_ready(client))
    return calls


class TestStdinSettingsRefusal:
    @pytest.mark.parametrize(
        "refusal", [_STDIN_REFUSAL, _OLD_CLI_REFUSAL], ids=["launcher", "old-cli"]
    )
    def test_a_refused_start_past_the_budget_starts_again_with_the_project_rules_loaded(
        self, tmp_path, monkeypatch, refusal
    ):
        client = _client(tmp_path)
        client._claude_rules_past_budget = True
        calls = _start_with(client, monkeypatch, [client_mod.AcpError(refusal)])

        assert calls == [False, True]
        assert client._claude_stdin_settings_refused is True

    def test_a_refusal_within_the_budget_is_raised_as_it_is(self, tmp_path, monkeypatch):
        client = _client(tmp_path)
        with pytest.raises(client_mod.AcpError, match="initialize-fields"):
            _start_with(client, monkeypatch, [client_mod.AcpError(_STDIN_REFUSAL)])

        assert client._claude_stdin_settings_refused is False

    def test_a_second_refusal_is_raised_as_it_is(self, tmp_path, monkeypatch):
        client = _client(tmp_path)
        client._claude_rules_past_budget = True
        refusals = [client_mod.AcpError(_STDIN_REFUSAL), client_mod.AcpError(_STDIN_REFUSAL)]
        with pytest.raises(client_mod.AcpError, match="initialize-fields"):
            _start_with(client, monkeypatch, refusals)


_HOOK = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo x"}]}]}}


def _below_a_held_root(tmp_path, _floor_monkeypatch, root_rules=()):
    """A session in a repository's sub-folder whose root ``settings.local.json`` is held,
    so Crew's own seed there rides the session's inline settings."""
    import kiro_crew.project_hooks_consent as consent

    store = tmp_path / "crew-home" / "project_hooks_consent.json"
    store.parent.mkdir()
    _floor_monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: store)
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / ".claude").mkdir()
    held = {**_HOOK, "permissions": {"ask": list(root_rules)}}
    (root / ".claude" / "settings.local.json").write_text(json.dumps(held), encoding="utf-8")
    sub = root / "pkg"
    sub.mkdir()
    client = _client(sub)
    _seeded(client)
    asyncio.run(client._prepare_claude_held_asks())
    assert "local" in client._claude_project_settings_hold.tiers
    return client


def _compact_bytes(settings) -> int:
    return len(json.dumps(settings, ensure_ascii=False, separators=(",", ":")).encode())


def _held_inline_bytes(client) -> int:
    """The bytes of the inline settings the hold carries: Crew's seed and the held rules."""
    from kiro_crew.agent_sdk.claude_project_settings_gate import carry_held_rules

    hold = client._claude_project_settings_hold
    return _compact_bytes(
        carry_held_rules(json.loads(json.dumps(client._claude_project_settings_seed)), hold)
    )


def _budget(monkeypatch, client, *, fits_without_own_asks: bool) -> None:
    """Put the budget one byte under the finished settings, and above or below what
    they come to without Crew's own file asks."""
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 10**9)
    sent = client._claude_session_meta()["claudeCode"]["options"]["settings"]
    own = set(client._claude_credential_asks) | set(client._claude_write_asks)
    own_bytes = sum(len(json.dumps(r)) + 1 for r in sent["permissions"]["ask"] if r in own)
    full = _compact_bytes(sent)
    budget = full - 1 if fits_without_own_asks else full - own_bytes - 1
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", budget)


def _refused_hint(client, monkeypatch) -> str:
    """Refuse the start over stdin; it is raised as it is with no retry. The chat's hint."""
    from kiro_crew.acp.client_turn_control import startup_failure_hint

    refusal = client_mod.AcpError(_STDIN_REFUSAL)
    with pytest.raises(client_mod.AcpError, match="initialize-fields"):
        _start_with(client, monkeypatch, [refusal])
    assert client._claude_stdin_settings_refused is False
    monkeypatch.setattr(
        "kiro_crew.acp.client_turn_control._client_harness_release",
        lambda _client: ("claude", "0.114.0"),
    )
    return startup_failure_hint(client, refusal, scheduled=False)


def _names_crews_rules(hint: str) -> bool:
    return (
        "Crew's ask rules for this computer's credential and write-protected files" in hint
        and "Run a claude that adds no --settings" in hint
        and "remove most of the permission rules" not in hint
    )


class TestHeldRootSeedPastTheBudget:
    def test_crews_seed_past_the_budget_goes_whole_with_every_rule(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        _budget(monkeypatch, client, fits_without_own_asks=True)
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert "local" not in options["settingSources"]
        assert set(_CREDENTIAL_ASKS) <= set(options["settings"]["permissions"]["ask"])
        assert "settingsDelivery" not in options
        assert client._claude_own_asks_past_budget is True

    def test_a_refused_start_keeps_every_rule_and_names_crews_rules(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        root_rules = ["Read(//repo/secret/**)"]
        client = _below_a_held_root(tmp_path, _floor_monkeypatch, root_rules)
        _budget(monkeypatch, client, fits_without_own_asks=True)
        client._claude_session_meta()

        assert _names_crews_rules(_refused_hint(client, monkeypatch))
        asks = client._claude_session_meta()["claudeCode"]["options"]["settings"]["permissions"]
        assert {*_CREDENTIAL_ASKS, *root_rules} <= set(asks["ask"])

    def test_rules_added_after_the_seed_count_when_the_settings_are_measured(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        # The seed and the held rules fit; the rules and keys added after them do not.
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        _budget(monkeypatch, client, fits_without_own_asks=True)
        assert (
            _held_inline_bytes(client) <= client_claude_session._CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET
        )
        client._claude_session_meta()

        assert client._claude_own_asks_past_budget is True
        assert _names_crews_rules(_refused_hint(client, monkeypatch))

    def test_a_side_chat_past_the_budget_keeps_its_deny_rules_and_names_crews_rules(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        client._side_read_only = True
        asyncio.run(client._prepare_claude_side_read_denies())
        _budget(monkeypatch, client, fits_without_own_asks=True)
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert options["settings"]["permissions"]["deny"]
        assert options["settings"]["disableAllHooks"] is True
        assert client._claude_own_asks_past_budget is True
        assert _names_crews_rules(_refused_hint(client, monkeypatch))

    def test_settings_too_long_without_crews_asks_get_the_folder_message(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        _budget(monkeypatch, client, fits_without_own_asks=False)
        client._claude_session_meta()

        assert client._claude_own_asks_past_budget is False
        hint = _refused_hint(client, monkeypatch)
        assert not _names_crews_rules(hint)
        assert "remove most of the permission rules" in hint

    def test_settings_within_the_budget_go_by_argv(self, tmp_path, monkeypatch, _floor_monkeypatch):
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 10**9)
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert client._claude_own_asks_past_budget is False
        assert options["settingsDelivery"] == "argv"

    def test_settings_of_about_108_kb_go_by_argv_off_windows(self, tmp_path, _floor_monkeypatch):
        # Crew's real seed under a 44-character home folder is about this size.
        pad = [f"Read(//repo/pad-{i:05d}/**)" for i in range(3_800)]
        client = _below_a_held_root(tmp_path, _floor_monkeypatch, pad)
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert 100_000 < _compact_bytes(options["settings"]) < 116_000
        delivery = None if platform_compat.IS_WINDOWS else "argv"
        assert options.get("settingsDelivery") == delivery


_FAKE_WRITE_ASKS = ["Edit(//fake-home/.kiro)", "Edit(//fake-home/.kiro/**)"]
_WRITE_BUDGET_WARNING = "the write-protected ask rules would make"


def _aux_settings(tmp_path, version):
    """The settings a bare request (a model probe, a fork) in *tmp_path* carries."""
    from kiro_crew.acp.claude_aux_settings import aux_claude_settings

    params = aux_claude_settings("claude", {"cwd": str(tmp_path)}, agent_version=version)
    return params["_meta"]["claudeCode"]["options"]["settings"]


class TestResavedSeedOnABareRequest:
    """A bare request in a folder whose seed Claude Code saved again carries the seed's
    rules inline. On an adapter below 0.114.0, which puts them on the command line, Crew's
    own file asks go past the argument limit, as a chat session's do; elsewhere every
    rule stays."""

    @pytest.fixture(autouse=True)
    def _resaved(self, tmp_path, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            client_claude_file_asks, "_claude_write_ask_rules", lambda: tuple(_FAKE_WRITE_ASKS)
        )
        _resave_seed(tmp_path)
        _floor_monkeypatch.setattr(client_claude_session, "_CLAUDE_SETTINGS_ARG_LIMIT", 200)

    @pytest.mark.parametrize(
        ("budget", "gone", "warning"),
        [
            (None, _FAKE_WRITE_ASKS, _WRITE_BUDGET_WARNING),
            (200, [*_FAKE_WRITE_ASKS, *_CREDENTIAL_ASKS], _CREDENTIAL_BUDGET_WARNING),
        ],
    )
    def test_crews_own_asks_go_past_the_argument_limit_in_the_flag(
        self, tmp_path, monkeypatch, caplog, budget, gone, warning
    ):
        if budget is None:
            # The budget the settings meet once the write-protected asks alone are gone.
            full = _aux_settings(tmp_path, "0.115.0")
            rest = [r for r in full["permissions"]["ask"] if r not in _FAKE_WRITE_ASKS]
            fitted = {**full, "permissions": {**full["permissions"], "ask": rest}}
            budget = len(json.dumps(fitted, ensure_ascii=False, separators=(",", ":")).encode())
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", budget)
        with caplog.at_level(logging.WARNING):
            settings = _aux_settings(tmp_path, "0.113.0")

        ask = settings["permissions"]["ask"]
        assert not set(gone) & set(ask)
        assert set(_CREW_ASKS) <= set(ask)
        assert set(_CREDENTIAL_ASKS) - set(gone) <= set(ask)
        assert settings["permissions"].get("deny") == _seed(tmp_path)["permissions"].get("deny")
        assert len(_logged(caplog, warning)) == 1

    @pytest.mark.parametrize(
        ("version", "edited"), [("0.115.0", False), (None, False), ("0.113.0", True)]
    )
    def test_every_rule_stays_over_stdin_unversioned_or_on_an_owner_edit(
        self, tmp_path, version, edited
    ):
        if edited:
            seed = _seed(tmp_path)
            seed["permissions"]["ask"].append("Bash(curl:*)")
            _settings(tmp_path).write_text(json.dumps(seed, indent=2) + "\n", encoding="utf-8")

        ask = _aux_settings(tmp_path, version)["permissions"]["ask"]

        assert {*_FAKE_WRITE_ASKS, *_CREDENTIAL_ASKS} <= set(ask)

    def test_a_seed_the_hold_marks_sensitive_is_not_read_again(self, tmp_path, monkeypatch):
        """The hold never reads a seed that links to a sensitive path, so neither does the
        fit when another held file's rules take the settings past the limit: the seed's
        provenance is not checked, and every rule stays."""
        from kiro_crew.agent_sdk import claude_project_settings_gate as gate

        project = {
            "env": {"A": "1"},
            "permissions": {"ask": [*_FAKE_WRITE_ASKS, *_CREDENTIAL_ASKS]},
        }
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps(project), encoding="utf-8")
        seed = _settings(tmp_path)
        monkeypatch.setattr(gate, "links_to_sensitive", lambda path: path == seed)

        def _read(path):
            raise AssertionError(f"reopened {path}")

        monkeypatch.setattr(client_claude_session, "_holds_crew_seed_claude_code_resaved", _read)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)

        settings = _aux_settings(tmp_path, "0.113.0")

        assert {*_FAKE_WRITE_ASKS, *_CREDENTIAL_ASKS} <= set(settings["permissions"]["ask"])

    def test_an_ask_another_held_file_carries_stays(self, tmp_path, monkeypatch):
        project = {"env": {"A": "1"}, "permissions": {"ask": [_CREDENTIAL_ASKS[0]]}}
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps(project), encoding="utf-8")
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)

        ask = _aux_settings(tmp_path, "0.113.0")["permissions"]["ask"]

        assert _CREDENTIAL_ASKS[0] in ask
        assert not set(_CREDENTIAL_ASKS[1:]) & set(ask)

    @pytest.mark.parametrize("kind", ["ask", "deny"])
    def test_no_warning_when_another_held_file_carries_every_credential_ask(
        self, tmp_path, monkeypatch, caplog, kind
    ):
        project = {"env": {"A": "1"}, "permissions": {kind: list(_CREDENTIAL_ASKS)}}
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps(project), encoding="utf-8")
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        with caplog.at_level(logging.WARNING):
            permissions = _aux_settings(tmp_path, "0.113.0")["permissions"]

        assert set(_CREDENTIAL_ASKS) <= set(permissions[kind])
        assert not set(_FAKE_WRITE_ASKS) & set(permissions["ask"])
        assert not _logged(caplog, _CREDENTIAL_BUDGET_WARNING)
        assert len(_logged(caplog, _WRITE_BUDGET_WARNING)) == 1

    def test_no_warning_when_another_held_file_denies_every_own_ask(
        self, tmp_path, monkeypatch, caplog
    ):
        denied = [*_CREDENTIAL_ASKS, *_FAKE_WRITE_ASKS]
        project = {"env": {"A": "1"}, "permissions": {"deny": denied}}
        (tmp_path / ".claude" / "settings.json").write_text(json.dumps(project), encoding="utf-8")
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        with caplog.at_level(logging.WARNING):
            permissions = _aux_settings(tmp_path, "0.113.0")["permissions"]

        assert set(denied) <= set(permissions["deny"])
        assert not _logged(caplog, _CREDENTIAL_BUDGET_WARNING)
        assert not _logged(caplog, _WRITE_BUDGET_WARNING)


_ARG_LIMIT_REFUSAL = "too long for the command line, where claude-agent-acp below 0.114.0"


def _orphaned_seed(tmp_path, monkeypatch, targets=_FAKE_TARGETS):
    """A project file with no provenance record whose rules are Crew's own credential
    asks, as a seed whose record is gone leaves, and a session excluding it."""
    monkeypatch.setattr(client_mod, "credential_rule_targets", lambda **_: targets)
    rules = [
        f"{tool}(/{path})" for tool in ("Read", "Edit") for t in targets for path in (t, f"{t}/**")
    ]
    _project_owned(tmp_path, {"permissions": {"ask": rules}})
    client = _client(tmp_path)
    client._claude_adapter_disk_version = "0.113.0"
    client._claude_cli_named = True
    _seeded(client)
    assert client._claude_local_settings_excluded is True
    assert set(rules) == set(client._claude_credential_asks)
    return client, rules


class TestOrphanedSeedInTheFlag:
    """In the flag, a project file that holds every one of Crew's credential asks keeps
    them all as its own rules: no warning says they were left out, and past one spawn's
    argument limit an adapter that puts the settings on the command line is refused
    before the spawn fails (``E2BIG`` on Linux)."""

    def test_its_asks_all_ride_with_no_warning(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        client, rules = _orphaned_seed(tmp_path, monkeypatch)
        with caplog.at_level(logging.WARNING):
            options = client._claude_session_meta()["claudeCode"]["options"]

        assert set(rules) <= set(options["settings"]["permissions"]["ask"])
        assert "settingsDelivery" not in options
        assert not _logged(caplog, _CREDENTIAL_BUDGET_WARNING)

    def test_a_write_protected_ask_it_drops_is_still_logged(self, tmp_path, monkeypatch, caplog):
        write_asks = ("Edit(//fake-home/.kiro/crew/config.json)",)
        monkeypatch.setattr(client_claude_file_asks, "_claude_write_ask_rules", lambda: write_asks)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        client, _ = _orphaned_seed(tmp_path, monkeypatch)
        with caplog.at_level(logging.WARNING):
            ask = client._claude_session_meta()["claudeCode"]["options"]["settings"]["permissions"]

        assert not set(write_asks) & set(ask["ask"])
        assert len(_logged(caplog, _WRITE_BUDGET_WARNING)) == 1
        assert not _logged(caplog, _CREDENTIAL_BUDGET_WARNING)

    @pytest.mark.parametrize("shared", [False, True], ids=["session", "shared"])
    def test_past_the_argument_limit_an_old_adapter_is_refused(self, tmp_path, monkeypatch, shared):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_SETTINGS_ARG_LIMIT", 300)
        client, rules = _orphaned_seed(tmp_path, monkeypatch)
        client._claude_restarts_on_stdin_refusal = not shared

        with pytest.raises(AcpToolGateUnroutable, match=_ARG_LIMIT_REFUSAL) as refused:
            client._claude_session_meta()
        assert "upgrade claude-agent-acp to 0.114.0" in str(refused.value)
        local = os.path.join(".claude", "settings.local.json")
        assert f"{local} ({len(rules)} deny/ask rules)" in str(refused.value)
        assert ("stdin, and restart the gateway, or" in str(refused.value)) is shared
        assert refused.value.transient is False and refused.value.user_worded is True

    @pytest.mark.parametrize("arm", ["unversioned", "unparsed", "suffixed", "bundled-cli"])
    def test_past_the_argument_limit_an_adapter_that_may_take_stdin_starts(
        self, tmp_path, monkeypatch, arm
    ):
        """An adapter whose version is unknown or not plain x.y.z, and one below 0.114.0
        that starts its own bundled CLI, keep the delivery left to the adapter."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_SETTINGS_ARG_LIMIT", 300)
        client, rules = _orphaned_seed(tmp_path, monkeypatch)
        if arm in ("unversioned", "unparsed", "suffixed"):
            client._agent_version_read = True
            client._agent_version = {
                "unversioned": "",
                "unparsed": "dev-build",
                "suffixed": "0.113.0-dev",
            }[arm]
        else:
            client._claude_cli_named = False
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert "settingsDelivery" not in options
        assert set(rules) <= set(options["settings"]["permissions"]["ask"])

    @pytest.mark.parametrize(
        ("shared", "delivery"), [(False, "initialize"), (True, None)], ids=["session", "shared"]
    )
    def test_past_the_argument_limit_a_new_adapter_starts(
        self, tmp_path, monkeypatch, shared, delivery
    ):
        """Over stdin, or on the shared runtime where the adapter's own choice is stdin."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_SETTINGS_ARG_LIMIT", 300)
        client, rules = _orphaned_seed(tmp_path, monkeypatch)
        client._agent_version_read, client._agent_version = True, "0.115.0"
        if shared:
            client._claude_restarts_on_stdin_refusal = False
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert options.get("settingsDelivery") == delivery
        assert set(rules) <= set(options["settings"]["permissions"]["ask"])

    @pytest.mark.parametrize(("count", "refused"), [(950, False), (1100, True)])
    def test_linux_limit_at_real_sizes(self, tmp_path, monkeypatch, count, refused):
        """As compact JSON, 950 targets' settings pass the 120,000-byte budget and fit
        Linux's 131,071-byte argument limit; 1,100 targets' do not fit it."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_SETTINGS_ARG_LIMIT", 131_071)
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 120_000)
        targets = tuple(f"/fake-home/cred-{i:05d}" for i in range(count))
        client, rules = _orphaned_seed(tmp_path, monkeypatch, targets)
        if refused:
            with pytest.raises(client_mod.AcpError, match=_ARG_LIMIT_REFUSAL):
                client._claude_session_meta()
            return
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert 120_000 < _compact_bytes(options["settings"]) <= 131_071
        assert set(rules) <= set(options["settings"]["permissions"]["ask"])

    def test_a_refusal_for_crews_own_asks_names_each_project_file(self, tmp_path, monkeypatch):
        """The issue's case: a long project file pushes Crew's credential asks out."""
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 600)
        rules = [f"Read(//srv/repro/dir-{i:05d}/**)" for i in range(40)]
        _project_owned(tmp_path, {"permissions": {"ask": rules}})
        checked_in = {"permissions": {"deny": ["Read(//srv/one)"]}}
        _settings(tmp_path).with_name("settings.json").write_text(
            json.dumps(checked_in), encoding="utf-8"
        )
        client = _client(tmp_path)
        client._claude_adapter_disk_version = "0.113.0"
        _seeded(client)

        with pytest.raises(AcpToolGateUnroutable, match=_REFUSAL) as refused:
            client._claude_session_meta()
        local, shared = (
            os.path.join(".claude", name) for name in ("settings.local.json", "settings.json")
        )
        named = f"{local} (40 deny/ask rules) and {shared} (1 deny/ask rules)"
        assert named in str(refused.value)

    @pytest.mark.parametrize("excluded", [False, True])
    def test_a_hold_with_rules_gives_general_advice_even_after_exclusion(self, tmp_path, excluded):
        from kiro_crew.agent_sdk.claude_project_settings_gate import HeldFile, ProjectSettingsHold

        client = _client(tmp_path)
        client._claude_local_settings_excluded = excluded
        client._claude_rules_files = (("settings.local.json", 40),)
        path = tmp_path.parent / ".claude" / "settings.local.json"
        client._claude_project_settings_hold = ProjectSettingsHold(
            (HeldFile("local", tmp_path.parent, path, ("hooks",)),), (("deny", "Read(//srv/one)"),)
        )
        fix = client_claude_file_asks._shorten_project_settings(client)
        assert fix == "shorten the project's .claude settings files"

    @pytest.mark.parametrize("named", [True, False])
    def test_the_launch_records_whether_it_names_the_cli(self, tmp_path, monkeypatch, named):
        from kiro_crew.acp.harness import claude as claude_mod

        monkeypatch.setattr(claude_mod, "_resolve_claude_code_executable", lambda: None)
        monkeypatch.setattr(claude_mod, "_sdk_bundles_native_binary", lambda _argv: True)
        client = _client(tmp_path)
        launch = claude_mod.ClaudeLaunch()
        launch._session = client
        launch._work_dir = tmp_path
        launch.apply_spawn_env({"CLAUDE_CODE_EXECUTABLE": "/opt/claude"} if named else {})

        assert client._claude_cli_named is named
