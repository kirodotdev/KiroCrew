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
