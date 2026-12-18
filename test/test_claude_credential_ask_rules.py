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

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client, _seed, _settings

from kiro_crew import model_registry as mr
from kiro_crew.acp import claude_code_release
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import client_claude_file_asks, client_claude_seed, client_claude_session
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


@pytest.fixture(autouse=True)
def _fake_targets(_floor_monkeypatch):
    """A fixed credential target set and a cold model cache, so the payload is exact."""
    _floor_monkeypatch.setattr(client_mod, "sandbox_credential_targets", lambda: _FAKE_TARGETS)
    # The write-protected asks have their own tests (test_claude_write_protected_ask_rules).
    _floor_monkeypatch.setattr(client_claude_file_asks, "_claude_write_ask_rules", lambda: ())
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
        """Past the budget whatever Crew leaves out, the settings go over stdin, which
        a plain claude takes: the exclusion and the tools stay, as on any folder."""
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
        assert set(project_asks) <= set(_envelope_ask(client))
        assert not _logged(caplog, "too long to pass to Claude Code")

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
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert client._claude_local_settings_excluded is True
        assert not getattr(client, "_claude_tools_withheld_reason", None)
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
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 200)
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

    def test_a_target_set_that_cannot_be_built_starts_without_them(
        self, tmp_path, monkeypatch, caplog
    ):
        def _unresolvable():
            raise OSError("the home root cannot be resolved")

        monkeypatch.setattr(client_mod, "sandbox_credential_targets", _unresolvable)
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


def _held_inline_bytes(client) -> int:
    """The bytes of the inline settings the hold carries: Crew's seed and the held rules."""
    from kiro_crew.agent_sdk.claude_project_settings_gate import carry_held_rules

    hold = client._claude_project_settings_hold
    settings = carry_held_rules(json.loads(json.dumps(client._claude_project_settings_seed)), hold)
    return len(json.dumps(settings, ensure_ascii=False, separators=(",", ":")).encode())


def _sent_settings_bytes(client) -> int:
    """The bytes of the finished settings the envelope sends, every rule in full."""
    settings = client._claude_session_meta()["claudeCode"]["options"]["settings"]
    return len(json.dumps(settings, ensure_ascii=False, separators=(",", ":")).encode())


def _list_bytes(rules) -> int:
    """What *rules* add to a compact JSON list, each with its separating comma."""
    return sum(len(json.dumps(rule)) + 1 for rule in rules)


#: The ``//path/**`` twins of the fake credential rules, which their bare forms cover.
_TWIN_ASKS = [rule for rule in _CREDENTIAL_ASKS if rule.endswith("/**)")]
_SHORT_ASKS = [rule for rule in _CREDENTIAL_ASKS if rule not in _TWIN_ASKS]


def _budget(monkeypatch, client, *, short_form_fits: bool) -> None:
    """Put the budget just under the finished settings, or under their short form."""
    full = _sent_settings_bytes(client)
    budget = full - 1 if short_form_fits else full - _list_bytes(_TWIN_ASKS) - 1
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", budget)


def _route_version_child(monkeypatch, run) -> None:
    """Run the version child through *run*, behind a pass-through sandbox wrap."""
    from kiro_crew import sandbox

    def wrap(argv, mode, **_options):
        return list(argv), {"PATH": "/usr/bin"}, None

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", wrap)
    monkeypatch.setattr(sandbox, "run_limited", run)


def _claude_code_release(monkeypatch, printed) -> None:
    """Make ``claude --version`` print *printed*; ``None`` makes it time out."""
    import subprocess

    def run(argv, **kwargs):
        assert argv[1:] == ["--version"]
        if printed is None:
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, stdout=printed, stderr="")

    _route_version_child(monkeypatch, run)
    monkeypatch.setattr(
        "kiro_crew.acp.harness.claude._resolve_claude_code_executable", lambda: "/opt/claude"
    )


def _refused_with_crews_rules_named(client, monkeypatch) -> None:
    """The refused start is raised as it is, and its message names Crew's own rules."""
    from kiro_crew.acp.client_turn_control import startup_failure_hint

    refusal = client_mod.AcpError(_STDIN_REFUSAL)
    with pytest.raises(client_mod.AcpError, match="initialize-fields"):
        _start_with(client, monkeypatch, [refusal])
    monkeypatch.setattr(
        "kiro_crew.acp.client_turn_control._client_harness_release",
        lambda _client: ("claude", "0.114.0"),
    )
    hint = startup_failure_hint(client, refusal, scheduled=False)
    assert "Crew's ask rules for this computer's credential files" in hint
    assert "Run a claude that adds no --settings" in hint
    assert "remove most of the permission rules" not in hint


def _side_chat_below_a_held_root(tmp_path, monkeypatch, _floor_monkeypatch):
    client = _below_a_held_root(tmp_path, _floor_monkeypatch)
    client._side_read_only = True
    asyncio.run(client._prepare_claude_side_read_denies())
    _claude_code_release(monkeypatch, "2.1.347 (Claude Code)")
    return client


def _side_chat_budget(monkeypatch, client, *, short_form_fits: bool) -> None:
    """Like :func:`_budget`, for a Side Chat, whose finished settings hold its deny rules."""
    _budget(monkeypatch, client, short_form_fits=short_form_fits)


class TestHeldRootSeedPastTheBudget:
    def test_crews_seed_past_the_budget_goes_whole_until_stdin_is_refused(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        _budget(monkeypatch, client, short_form_fits=True)
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert "local" not in options["settingSources"]
        assert set(_CREDENTIAL_ASKS) <= set(options["settings"]["permissions"]["ask"])
        assert "settingsDelivery" not in options
        assert client._claude_held_settings_past_budget is True
        assert client._claude_own_asks_past_budget is True

    def test_a_refused_start_starts_again_with_crews_own_file_asks_in_short_form(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        root_rules = ["Read(//repo/secret/**)"]
        client = _below_a_held_root(tmp_path, _floor_monkeypatch, root_rules)
        _budget(monkeypatch, client, short_form_fits=True)
        _claude_code_release(monkeypatch, "2.1.347 (Claude Code)")
        # The first start's envelope, which the refusal below answers.
        client._claude_session_meta()
        calls = _start_with(client, monkeypatch, [client_mod.AcpError(_STDIN_REFUSAL)])
        assert calls == [False, True]
        options = client._claude_session_meta()["claudeCode"]["options"]

        asks = options["settings"]["permissions"]["ask"]
        assert "local" not in options["settingSources"]
        assert set(root_rules) <= set(asks)
        assert set(_SHORT_ASKS) <= set(asks)
        assert not set(_TWIN_ASKS) & set(asks)
        assert options["settingsDelivery"] == "argv"

    def test_settings_past_the_budget_only_after_the_seed_still_start_again_in_short_form(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        # The seed and held rules fit; the rules and keys added after them do not.
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        _budget(monkeypatch, client, short_form_fits=True)
        assert (
            _held_inline_bytes(client) <= client_claude_session._CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET
        )
        _claude_code_release(monkeypatch, "2.1.347 (Claude Code)")
        client._claude_session_meta()
        assert client._claude_held_settings_past_budget is True
        calls = _start_with(client, monkeypatch, [client_mod.AcpError(_STDIN_REFUSAL)])
        assert calls == [False, True]
        options = client._claude_session_meta()["claudeCode"]["options"]

        assert not set(_TWIN_ASKS) & set(options["settings"]["permissions"]["ask"])
        assert options["settingsDelivery"] == "argv"

    def test_a_refused_side_chat_starts_again_keeping_crews_asks_in_short_form(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        client = _side_chat_below_a_held_root(tmp_path, monkeypatch, _floor_monkeypatch)
        _side_chat_budget(monkeypatch, client, short_form_fits=True)
        client._claude_session_meta()
        calls = _start_with(client, monkeypatch, [client_mod.AcpError(_STDIN_REFUSAL)])
        assert calls == [False, True]
        options = client._claude_session_meta()["claudeCode"]["options"]
        permissions = options["settings"]["permissions"]

        assert set(_SHORT_ASKS) <= set(permissions["ask"])
        assert not set(_TWIN_ASKS) & set(permissions["ask"])
        assert permissions["deny"]
        assert options["settingsDelivery"] == "argv"

    def test_a_side_chat_too_long_with_its_deny_rules_keeps_the_refusal(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        client = _side_chat_below_a_held_root(tmp_path, monkeypatch, _floor_monkeypatch)
        _side_chat_budget(monkeypatch, client, short_form_fits=False)
        client._claude_session_meta()

        assert client._claude_held_settings_past_budget is False
        _refused_with_crews_rules_named(client, monkeypatch)
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert set(_CREDENTIAL_ASKS) <= set(options["settings"]["permissions"]["ask"])

    def test_crews_asks_too_long_even_in_short_form_stay_and_the_refusal_names_them(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        _budget(monkeypatch, client, short_form_fits=False)
        _claude_code_release(monkeypatch, "2.1.347 (Claude Code)")
        client._claude_session_meta()

        assert client._claude_held_settings_past_budget is False
        assert client._claude_own_asks_past_budget is True
        _refused_with_crews_rules_named(client, monkeypatch)

    @pytest.mark.parametrize(
        "printed",
        ["2.1.346 (Claude Code)", "claude (unknown build)", "", None],
        ids=["older", "no-release", "empty", "timeout"],
    )
    def test_a_claude_code_not_measured_keeps_the_refusal_and_every_rule(
        self, tmp_path, monkeypatch, _floor_monkeypatch, printed
    ):
        client = _below_a_held_root(tmp_path, _floor_monkeypatch)
        _budget(monkeypatch, client, short_form_fits=True)
        _claude_code_release(monkeypatch, printed)
        client._claude_session_meta()

        assert client._claude_held_settings_past_budget is True
        _refused_with_crews_rules_named(client, monkeypatch)
        assert client._claude_stdin_settings_refused is False
        options = client._claude_session_meta()["claudeCode"]["options"]
        assert set(_CREDENTIAL_ASKS) <= set(options["settings"]["permissions"]["ask"])

    def test_held_rules_alone_past_the_budget_are_raised_as_they_are(
        self, tmp_path, monkeypatch, _floor_monkeypatch
    ):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 300)
        root_rules = [f"Read(//repo/secret-{n}/**)" for n in range(20)]
        client = _below_a_held_root(tmp_path, _floor_monkeypatch, root_rules)
        client._claude_session_meta()

        assert client._claude_held_settings_past_budget is False
        assert client._claude_own_asks_past_budget is False
        with pytest.raises(client_mod.AcpError, match="initialize-fields"):
            _start_with(client, monkeypatch, [client_mod.AcpError(_STDIN_REFUSAL)])


class TestShortFormOfOwnFileAsks:
    def test_only_a_twin_whose_bare_rule_crew_also_built_is_left_out(self, tmp_path):
        client = _client(tmp_path)
        client._claude_credential_asks = (
            "Read(//h/.aws)",
            "Read(//h/.aws/**)",
            "Read(//h/lone/**)",
        )
        client._claude_write_asks = ("Edit(//**/.claude/**)",)
        project = {"Read(//p/x/**)"}
        inline = {
            "permissions": {
                "ask": [
                    "Bash",
                    "Read(//h/.aws)",
                    "Read(//h/.aws/**)",
                    "Read(//h/lone/**)",
                    "Edit(//**/.claude/**)",
                    "Read(//p/x/**)",
                ]
            }
        }

        client_claude_file_asks._compact_inline_own_file_asks(client, inline, project)

        assert inline["permissions"]["ask"] == [
            "Bash",
            "Read(//h/.aws)",
            "Read(//h/lone/**)",
            "Edit(//**/.claude/**)",
            "Read(//p/x/**)",
        ]

    def test_a_project_rule_that_matches_a_twin_stays(self, tmp_path):
        client = _client(tmp_path)
        client._claude_credential_asks = ("Read(//h/.aws)", "Read(//h/.aws/**)")
        inline = {"permissions": {"ask": ["Read(//h/.aws)", "Read(//h/.aws/**)"]}}

        client_claude_file_asks._compact_inline_own_file_asks(client, inline, {"Read(//h/.aws/**)"})

        assert inline["permissions"]["ask"] == ["Read(//h/.aws)", "Read(//h/.aws/**)"]


class TestClaudeCodeRelease:
    @pytest.mark.parametrize(
        ("printed", "covers"),
        [
            ("2.1.347 (Claude Code)", True),
            ("claude 2.1.347.1972 (Vendored Claude Code, channel stable)", True),
            ("2.2.0 (Claude Code)", True),
            ("2.1.346 (Claude Code)", False),
            ("1.9.999 (Claude Code)", False),
            ("Claude Code", False),
            (None, False),
        ],
    )
    def test_only_a_measured_release_or_newer_takes_the_short_form(
        self, tmp_path, monkeypatch, printed, covers
    ):
        _claude_code_release(monkeypatch, printed)
        client = _client(tmp_path)

        assert claude_code_release._claude_code_covers_paths_below_rules(client) is covers

    def test_a_pinned_build_is_the_one_asked(self, tmp_path, monkeypatch):
        import subprocess

        asked = []

        def run(argv, **_kwargs):
            asked.append(argv[0])
            return subprocess.CompletedProcess(argv, 0, stdout="2.1.400", stderr="")

        _route_version_child(monkeypatch, run)
        client = _client(tmp_path)
        client._claude_code_pinned = "/pinned/claude"

        assert claude_code_release._claude_code_covers_paths_below_rules(client) is True
        assert asked == ["/pinned/claude"]

    def test_no_executable_or_one_that_cannot_start_reads_as_not(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "kiro_crew.acp.harness.claude._resolve_claude_code_executable", lambda: None
        )
        client = _client(tmp_path)
        assert claude_code_release._claude_code_covers_paths_below_rules(client) is False

        def run(argv, **_kwargs):
            raise FileNotFoundError(argv[0])

        _route_version_child(monkeypatch, run)
        client._claude_code_pinned = "/gone/claude"
        assert claude_code_release._claude_code_covers_paths_below_rules(client) is False

    def test_the_version_child_runs_in_the_sessions_sandbox(self, tmp_path, monkeypatch):
        import subprocess

        from kiro_crew import sandbox

        launcher = tmp_path / "launcher"
        launcher.write_text("")
        spawned = []

        def wrap(argv, mode, **options):
            assert options.get("strip_python_env") is True
            assert options["env"]["PATH"] == "/version-manager/node/bin:/usr/bin"
            return ["/sandbox", mode, *argv], {"PATH": "/usr/bin"}, str(launcher)

        def run(argv, **kwargs):
            spawned.append((argv, kwargs["env"]))
            return subprocess.CompletedProcess(argv, 0, stdout="2.1.400", stderr="")

        monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", wrap)
        monkeypatch.setattr(sandbox, "run_limited", run)
        monkeypatch.setenv("PATH", "/usr/bin")
        monkeypatch.setattr(
            client_mod, "augmented_path", lambda base: f"/version-manager/node/bin:{base}"
        )
        client = _client(tmp_path)
        client._claude_code_pinned = "/pinned/claude"

        assert claude_code_release._claude_code_covers_paths_below_rules(client) is True
        assert spawned == [
            (
                ["/sandbox", client.sandbox_mode, "/pinned/claude", "--version"],
                {"PATH": "/usr/bin"},
            )
        ]
        assert not launcher.exists()

    def test_no_sandbox_reads_as_not(self, tmp_path, monkeypatch):
        from kiro_crew import sandbox

        def wrap(argv, mode, **_options):
            raise sandbox.SandboxUnavailableError("no backend", "no_backend", "probe said no")

        def run(argv, **_kwargs):
            raise AssertionError("the version child must not run outside the sandbox")

        monkeypatch.setattr(sandbox, "sandboxed_spawn_argv", wrap)
        monkeypatch.setattr(sandbox, "run_limited", run)
        client = _client(tmp_path)
        client._claude_code_pinned = "/pinned/claude"

        assert claude_code_release._claude_code_covers_paths_below_rules(client) is False
