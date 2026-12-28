"""Claude's file-edit tools ask Crew before they write a static write-protected row.

Crew's write floor refuses an agent's edit of the files it trusts (another harness's
configuration, kiro-cli agent specs and MCP registry, the user's Claude settings, Crew's
own protected files), but it sees only a call Claude asks about, and Claude approves
some edits on its own. A ``permissions.ask`` rule for ``Edit`` on each
:func:`~kiro_crew.security.write_protected_home_targets` entry sends such an edit to the
gate. These tests pin the targets, where the rules ride (every seed, after the
credential-path asks; the exclusion path's inline settings; the envelope of a session
whose seed Crew does not govern), that the command line drops them first, that their
build fails open apart from the credential-path one, and that a Side Chat seeds them
while its inline settings do not carry them.

The target sets are replaced by fake ones, except where the anchoring itself is under
test, which runs against a fake home under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import ntpath
import os
import threading
import types
from pathlib import Path

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from acp_seed_provenance_helpers import _client, _seed, _settings

from kiro_crew import model_registry as mr
from kiro_crew import project_mcp_files, security
from kiro_crew.acp import client as client_mod
from kiro_crew.acp import client_claude_file_asks, client_claude_seed, client_claude_session
from kiro_crew.acp.claude_aux_settings import _without_resaved_seed_asks
from kiro_crew.acp.client_claude_file_asks import (
    _GITIGNORE_PATTERN_CHARS,
    _ask_cuts,
    _claude_write_ask_rules,
    _own_ask_sets,
)
from kiro_crew.agent_sdk import native_allow_stores
from kiro_crew.agent_sdk.claude_project_settings_gate import project_settings_hold

_SCHEDULER_TOOLS = ["CronCreate", "CronDelete", "ScheduleWakeup"]
#: The shell, file-write and web-fetch asks every session that did not request
#: Claude's ``auto`` mode carries after them (``_CLAUDE_GATE_ASK_RULES``).
_GATE_ASKS = ["Bash", "Edit", "MultiEdit", "NotebookEdit", "Write", "WebFetch"]
_CREW_ASKS = [*_SCHEDULER_TOOLS, *_GATE_ASKS]
_CREDENTIAL_ASKS = [
    "Read(//fake-home/.aws)",
    "Read(//fake-home/.aws/**)",
    "Edit(//fake-home/.aws)",
    "Edit(//fake-home/.aws/**)",
]
_HOME_WRITE_ASKS = [
    "Edit(//fake-home/.kiro/agents)",
    "Edit(//fake-home/.kiro/agents/**)",
    "Edit(//fake-home/.codex/config.toml)",
    "Edit(//fake-home/.codex/config.toml/**)",
]
#: A project's own harness config and MCP files, by name under any folder from the root.
_PROJECT_WRITE_ASKS = [
    "Edit(//**/.claude/settings.json)",
    "Edit(//**/.claude/settings.local.json)",
    "Edit(//**/.codex/config.toml)",
    "Edit(//**/opencode.json)",
    "Edit(//**/opencode.jsonc)",
    "Edit(//**/.opencode/**)",
    "Edit(//**/.pi/settings.json)",
    "Edit(//**/.pi/mcp.json)",
    "Edit(//**/.pi/extensions/**)",
    "Edit(//**/mimocode.json)",
    "Edit(//**/mimocode.jsonc)",
    "Edit(//**/.mimocode/**)",
    "Edit(//**/.agents/hooks.json)",
    "Edit(//**/.agents/plugins.json)",
    "Edit(//**/.agents/plugins/**)",
    "Edit(//**/.agents/mcp_config.json)",
    "Edit(//**/.agent/hooks.json)",
    "Edit(//**/.agent/plugins.json)",
    "Edit(//**/.agent/plugins/**)",
    "Edit(//**/.agent/mcp_config.json)",
    "Edit(//**/_agents/hooks.json)",
    "Edit(//**/_agents/plugins.json)",
    "Edit(//**/_agents/plugins/**)",
    "Edit(//**/_agents/mcp_config.json)",
    "Edit(//**/_agent/hooks.json)",
    "Edit(//**/_agent/plugins.json)",
    "Edit(//**/_agent/plugins/**)",
    "Edit(//**/_agent/mcp_config.json)",
    "Edit(//**/.kiro/settings/mcp.json)",
    "Edit(//**/.mcp.json)",
]
_WRITE_ASKS = [*_HOME_WRITE_ASKS, *_PROJECT_WRITE_ASKS]
_CREDENTIAL_BUILD_WARNING = "credential-path ask rules of a claude session could not be built"
_WRITE_BUILD_WARNING = "write-protected ask rules of a claude session could not be built"
_CREDENTIAL_BUDGET_WARNING = "the credential-path ask rules would make"
_WRITE_BUDGET_WARNING = "the write-protected ask rules would make"


@pytest.fixture(autouse=True)
def _fake_targets(_floor_monkeypatch):
    """Fixed target sets and a cold model cache, so the payload is exact."""
    _floor_monkeypatch.setattr(
        client_mod, "credential_rule_targets", lambda: ("/fake-home/.aws",), raising=False
    )
    _floor_monkeypatch.setattr(
        client_mod,
        "write_protected_home_targets",
        lambda: ("/fake-home/.kiro/agents", "/fake-home/.codex/config.toml"),
        raising=False,
    )
    # No fake row is one the cuts leave out first (test_past_the_budget_a_session_keeps_...).
    _floor_monkeypatch.setattr(client_claude_file_asks, "_claude_cut_first_write_asks", frozenset)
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
    """A session whose seed Crew neither writes nor governs: only the envelope is left."""
    _project_owned(tmp_path, {"permissions": {}})
    client = _client(tmp_path)
    client._claude_adapter_disk_version = "0.83.0"
    return client


def _excluded(tmp_path, **kw):
    """A session that leaves a project-owned seed out and carries its settings inline."""
    _project_owned(tmp_path, {"permissions": {"ask": ["Bash(git push:*)"]}})
    client = _client(tmp_path, **kw)
    client._claude_adapter_disk_version = "0.84.0"
    return client


def _envelope_ask(client) -> list[str]:
    options = client._claude_session_meta()["claudeCode"]["options"]
    return ((options.get("settings") or {}).get("permissions") or {}).get("ask") or []


def _budget_between(monkeypatch, low: list[str], high: list[str]) -> None:
    """A command-line budget halfway between settings asking *low* and asking *high*.

    The margin on each side covers the few other keys a session's settings carry
    (a requested ``defaultMode``), which are far shorter than the write asks.
    """

    def size(ask: list[str]) -> int:
        settings = {"permissions": {"ask": ask}}
        return len(json.dumps(settings, ensure_ascii=False, separators=(",", ":")).encode())

    assert size(high) - size(low) > 100
    monkeypatch.setattr(
        client_claude_session,
        "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET",
        (size(low) + size(high)) // 2,
    )


def _logged(caplog, text: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if text in r.getMessage()]


class TestWriteProtectedAskRules:
    @pytest.mark.parametrize("mode", [None, "auto", "default"])
    def test_every_seed_carries_them_after_the_credential_asks(self, tmp_path, mode):
        client = _client(tmp_path, permission_mode=mode)
        _seeded(client)
        crew_asks = _SCHEDULER_TOOLS if mode == "auto" else _CREW_ASKS

        assert _seed(tmp_path)["permissions"]["ask"] == [
            *crew_asks,
            *_CREDENTIAL_ASKS,
            *_WRITE_ASKS,
        ]
        assert _envelope_ask(client) == crew_asks

    def test_an_ungoverned_session_carries_them_in_its_envelope(self, tmp_path):
        client = _declined(tmp_path)
        _seeded(client)

        assert client._claude_settings_authored is False
        assert _envelope_ask(client) == [*_CREW_ASKS, *_CREDENTIAL_ASKS, *_WRITE_ASKS]

    def test_the_exclusion_path_carries_them_inline(self, tmp_path):
        client = _excluded(tmp_path)
        _seeded(client)

        assert client._claude_local_settings_excluded is True
        assert _envelope_ask(client) == [
            *_CREW_ASKS,
            *_CREDENTIAL_ASKS,
            *_WRITE_ASKS,
            "Bash(git push:*)",
        ]

    def test_the_envelope_drops_them_first_and_keeps_the_credential_asks(
        self, tmp_path, monkeypatch, caplog
    ):
        _budget_between(
            monkeypatch,
            [*_CREW_ASKS, *_CREDENTIAL_ASKS],
            [*_CREW_ASKS, *_CREDENTIAL_ASKS, *_WRITE_ASKS],
        )
        client = _declined(tmp_path)
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            ask = _envelope_ask(client)

        assert ask == [*_CREW_ASKS, *_CREDENTIAL_ASKS]
        assert len(_logged(caplog, _WRITE_BUDGET_WARNING)) == 1
        assert not _logged(caplog, _CREDENTIAL_BUDGET_WARNING)

    def test_the_exclusion_drops_them_first_and_keeps_the_credential_asks(
        self, tmp_path, monkeypatch, caplog
    ):
        _budget_between(
            monkeypatch,
            [*_CREW_ASKS, *_CREDENTIAL_ASKS, "Bash(git push:*)"],
            [*_CREW_ASKS, *_CREDENTIAL_ASKS, *_WRITE_ASKS, "Bash(git push:*)"],
        )
        client = _excluded(tmp_path)
        with caplog.at_level(logging.WARNING):
            _seeded(client)

        assert client._claude_local_settings_excluded is True
        assert _envelope_ask(client) == [*_CREW_ASKS, *_CREDENTIAL_ASKS, "Bash(git push:*)"]
        assert len(_logged(caplog, _WRITE_BUDGET_WARNING)) == 1
        assert not _logged(caplog, _CREDENTIAL_BUDGET_WARNING)

    def test_settings_too_long_for_either_go_without_both(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 60)
        declined = _declined(tmp_path / "declined")
        excluded = _excluded(tmp_path / "excluded")
        with caplog.at_level(logging.WARNING):
            _seeded(declined)
            _seeded(excluded)

        assert _envelope_ask(declined) == _CREW_ASKS
        assert _envelope_ask(excluded) == [*_CREW_ASKS, "Bash(git push:*)"]
        # One warning per session: the credential-path one.
        assert len(_logged(caplog, _CREDENTIAL_BUDGET_WARNING)) == 2
        assert not _logged(caplog, _WRITE_BUDGET_WARNING)

    def test_a_write_build_that_fails_keeps_the_credential_asks(
        self, tmp_path, monkeypatch, caplog
    ):
        def _unresolvable():
            raise OSError("the home root cannot be resolved")

        monkeypatch.setattr(client_mod, "write_protected_home_targets", _unresolvable)
        client = _client(tmp_path)
        with caplog.at_level(logging.WARNING):
            _seeded(client)

        assert client._claude_write_asks == ()
        assert _seed(tmp_path)["permissions"]["ask"] == [*_CREW_ASKS, *_CREDENTIAL_ASKS]
        assert len(_logged(caplog, _WRITE_BUILD_WARNING)) == 1
        assert not _logged(caplog, _CREDENTIAL_BUILD_WARNING)

    def test_a_credential_build_that_fails_keeps_the_write_asks(
        self, tmp_path, monkeypatch, caplog
    ):
        def _unresolvable():
            raise OSError("the home root cannot be resolved")

        monkeypatch.setattr(client_mod, "credential_rule_targets", _unresolvable)
        client = _declined(tmp_path)
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            ask = _envelope_ask(client)

        assert client._claude_credential_asks == ()
        assert ask == [*_CREW_ASKS, *_WRITE_ASKS]
        assert len(_logged(caplog, _CREDENTIAL_BUILD_WARNING)) == 1
        assert not _logged(caplog, _WRITE_BUILD_WARNING)

    def test_a_side_chat_seeds_them_and_its_inline_settings_do_not(self, tmp_path):
        side = _client(tmp_path / "side", side_read_only=True)
        _seeded(side)
        asyncio.run(side._prepare_claude_side_read_denies())
        excluded = _excluded(tmp_path / "excluded", side_read_only=True)
        _seeded(excluded)
        asyncio.run(excluded._prepare_claude_side_read_denies())

        # The same seed as a sibling session's, so the two can share one file.
        assert _seed(tmp_path / "side")["permissions"]["ask"] == [
            *_CREW_ASKS,
            *_CREDENTIAL_ASKS,
            *_WRITE_ASKS,
        ]
        assert not set(_envelope_ask(side)) & set(_WRITE_ASKS)
        assert excluded._claude_local_settings_excluded is True
        assert not set(_envelope_ask(excluded)) & set(_WRITE_ASKS + _CREDENTIAL_ASKS)

    def test_a_zero_tool_envelope_carries_none(self, tmp_path):
        client = _declined(tmp_path)
        _seeded(client)
        client._spec_zero_tools = True

        assert not set(_envelope_ask(client)) & set(_WRITE_ASKS)

    def test_a_sibling_crew_seeds_copy_is_not_read_as_project_rules(
        self, tmp_path, monkeypatch, caplog
    ):
        # A sibling's seed with other permissions cannot be shared, so this session
        # leaves it out; the write asks it carries are Crew's, not the project's.
        owner = _client(tmp_path, permission_mode="default")
        _seeded(owner)
        assert _seed(tmp_path)["permissions"]["ask"] == [
            *_CREW_ASKS,
            *_CREDENTIAL_ASKS,
            *_WRITE_ASKS,
        ]
        _budget_between(
            monkeypatch,
            [*_CREW_ASKS, *_CREDENTIAL_ASKS],
            [*_CREW_ASKS, *_CREDENTIAL_ASKS, *_WRITE_ASKS],
        )
        sibling = _client(tmp_path, permission_mode="auto")
        sibling._claude_adapter_disk_version = "0.84.0"
        with caplog.at_level(logging.WARNING):
            _seeded(sibling)
            ask = _envelope_ask(sibling)

        assert sibling._claude_local_settings_excluded is True
        # The requested-auto sibling carries no gate asks of its own; the owner's
        # seed it leaves out does, so they ride inline as that file's rules.
        assert ask == [*_SCHEDULER_TOOLS, *_CREDENTIAL_ASKS, *_GATE_ASKS]
        assert len(_logged(caplog, _WRITE_BUDGET_WARNING)) == 1
        # The pre-prompt re-read reads the sibling's seed the same way, so it does
        # not stop the session for the rules the budget left out.
        asyncio.run(sibling._verify_claude_project_denies_unchanged())


@pytest.mark.skipif(os.name == "nt", reason="the home folder is a symlink, POSIX only")
class TestHomeFolderWithTwoSpellings:
    """A symlinked home names every row twice; the repeats go before any set does."""

    @pytest.fixture
    def asks(self, tmp_path, _floor_monkeypatch):
        """``(written, resolved)`` asks of each set, the seed listing them in turn."""
        resolved = (tmp_path / "data").resolve() / "home"
        resolved.mkdir(parents=True)
        written = tmp_path.resolve() / "home"
        written.symlink_to(resolved)
        _floor_monkeypatch.setattr(Path, "home", lambda: written)
        homes = (written, resolved)
        for name, rows in (
            ("credential_rule_targets", (".aws", ".ssh")),
            ("write_protected_home_targets", (".kiro/agents", ".codex")),
        ):
            targets = tuple(f"{home}/{row}" for home in homes for row in rows)
            _floor_monkeypatch.setattr(client_mod, name, lambda t=targets: t, raising=False)

        def rules(tool, home, rows):
            return [f"{tool}(/{home}/{row}{end})" for row in rows for end in ("", "/**")]

        credential = [
            [r for tool in ("Read", "Edit") for r in rules(tool, home, (".aws", ".ssh"))]
            for home in homes
        ]
        write = [rules("Edit", home, (".kiro/agents", ".codex")) for home in homes]
        return credential, write

    @pytest.fixture(params=["declined", "excluded"])
    def session(self, request, tmp_path):
        build = {"declined": _declined, "excluded": _excluded}[request.param]
        return lambda: build(tmp_path / "work")

    def _own(self, session, caplog):
        client = session()
        with caplog.at_level(logging.WARNING):
            _seeded(client)
            ask = _envelope_ask(client)
        return {rule for rule in ask if rule not in (*_CREW_ASKS, "Bash(git push:*)")}

    def test_settings_that_fit_keep_both_spellings(self, asks, session, caplog):
        (cred, cred_again), (write, write_again) = asks

        assert self._own(session, caplog) == {
            *cred,
            *cred_again,
            *write,
            *write_again,
            *_PROJECT_WRITE_ASKS,
        }

    @pytest.mark.parametrize("kept", ["write", "write-dropped", "both", "credential", "none"])
    def test_a_set_loses_its_repeats_before_it_goes(self, asks, session, monkeypatch, caplog, kept):
        (cred, cred_again), (write, write_again) = asks
        # What each form carries, in the order they are tried.
        forms = {
            "write": [*cred, *cred_again, *write, *_PROJECT_WRITE_ASKS],
            "write-dropped": [*cred, *cred_again],
            "both": [*cred, *write, *_PROJECT_WRITE_ASKS],
            "credential": cred,
            "none": [],
        }
        # Only the form under test fits, so the order is the code's, not the sizes'.
        tried = []

        def fits(settings):
            asked = settings["permissions"]["ask"]
            own = {r for r in asked if r not in (*_CREW_ASKS, "Bash(git push:*)")}
            tried.append(own)
            return own == set(forms[kept])

        monkeypatch.setattr(client_claude_session, "_fits_credential_ask_argv_budget", fits)

        assert self._own(session, caplog) == set(forms[kept])
        order = [set(form) for form in forms.values()]
        reached = order[: order.index(set(forms[kept])) + 1]
        # Both sets whole are measured first, and the exclusion measures the project's
        # rules on their own; neither is a cut.
        ladder = [own for own in tried if own and own != {*forms["write"], *write_again}]
        ladder = [own for i, own in enumerate(ladder) if own not in ladder[:i]]
        assert ladder == [form for form in reached if form]
        # A set left out is warned about, once; a repeat left out is not.
        assert bool(_logged(caplog, _WRITE_BUDGET_WARNING)) is (
            kept in ("write-dropped", "credential")
        )
        assert bool(_logged(caplog, _CREDENTIAL_BUDGET_WARNING)) is (kept == "none")

    def test_a_failed_write_build_leaves_the_credential_repeats_to_cut(
        self, asks, session, monkeypatch, caplog
    ):
        (cred, _), _ = asks

        def _unresolvable():
            raise OSError("the home root cannot be resolved")

        monkeypatch.setattr(client_mod, "write_protected_home_targets", _unresolvable)
        monkeypatch.setattr(
            client_claude_session,
            "_fits_credential_ask_argv_budget",
            lambda settings: len(settings["permissions"]["ask"]) <= len(cred) + len(_CREW_ASKS) + 1,
        )

        assert self._own(session, caplog) == set(cred)
        # No write-protected rule was there to leave out, so nothing says one was.
        assert not _logged(caplog, _WRITE_BUDGET_WARNING)
        assert not _logged(caplog, _CREDENTIAL_BUDGET_WARNING)

    def test_a_new_start_forgets_the_repeats_of_the_last_one(self, asks, tmp_path, monkeypatch):
        (_, cred_again), (_, write_again) = asks
        client = _client(tmp_path / "work")
        _seeded(client)
        assert client._claude_respelled_asks == {*cred_again, *write_again}

        def _unreadable(_rules):
            raise OSError("the home root cannot be resolved")

        monkeypatch.setattr(client_claude_file_asks, "_respelled_home_asks", _unreadable)
        _seeded(client)

        assert client._claude_respelled_asks == frozenset()

    def test_the_home_is_resolved_off_the_event_loop(self, asks, tmp_path, monkeypatch):
        seen = []
        real = client_claude_file_asks._respelled_home_asks

        def _watched(rules):
            seen.append(threading.current_thread() is threading.main_thread())
            return real(rules)

        monkeypatch.setattr(client_claude_file_asks, "_respelled_home_asks", _watched)
        _seeded(_client(tmp_path / "work"))

        assert seen == [False]

    @pytest.mark.parametrize("pair", [True, False], ids=["both-spellings", "resolved-only"])
    def test_a_bare_request_cuts_only_the_repeats_its_settings_pair(
        self, asks, tmp_path, monkeypatch, caplog, pair
    ):
        (cred, cred_again), (write, write_again) = asks
        monkeypatch.setattr(client_claude_session, "_within_settings_arg_limit", lambda _s: False)
        monkeypatch.setattr(
            client_claude_session, "_holds_crew_seed_claude_code_resaved", lambda _p: True
        )
        ask = [*cred_again, *write_again, *((*cred, *write) if pair else ())]
        monkeypatch.setattr(
            client_claude_session,
            "_fits_credential_ask_argv_budget",
            lambda settings: (
                len(settings["permissions"]["ask"]) <= len(cred) + len(write) - 1
                if not pair
                else set(settings["permissions"]["ask"]) == {*cred, *write}
            ),
        )
        hold = project_settings_hold(str(tmp_path / "work"), local_is_crews=True)
        with caplog.at_level(logging.WARNING):
            fitted = _without_resaved_seed_asks(
                str(tmp_path / "work"), {"permissions": {"ask": ask}}, hold
            )

        # With one spelling there is nothing to repeat: the write asks go, and are named.
        assert set(fitted["permissions"]["ask"]) == ({*cred, *write} if pair else set(cred_again))
        assert bool(_logged(caplog, _WRITE_BUDGET_WARNING)) is not pair

    def test_only_the_resolved_copy_of_a_named_pair_repeats(self, asks, tmp_path):
        (cred, cred_again), _ = asks
        home = (tmp_path / "data" / "home").resolve()
        alone = f"Read(/{home}/only-here)"
        beside = f"Read(/{home}-2/.aws)"

        repeats = client_claude_file_asks._respelled_home_asks(
            [*cred, *cred_again, alone, beside, *_PROJECT_WRITE_ASKS]
        )

        assert repeats == set(cred_again)

    def test_a_home_with_one_spelling_has_no_repeats(self, tmp_path, monkeypatch):
        home = tmp_path.resolve()
        monkeypatch.setattr(Path, "home", lambda: home)

        assert client_claude_file_asks._respelled_home_asks([f"Read(/{home}/.aws)"]) == set()

    def test_a_home_that_cannot_be_read_keeps_every_rule(self, asks, tmp_path, monkeypatch):
        def _unreadable(_rules):
            raise OSError("the home root cannot be resolved")

        monkeypatch.setattr(client_claude_file_asks, "_respelled_home_asks", _unreadable)
        client = _client(tmp_path / "work")
        _seeded(client)

        assert client._claude_respelled_asks == frozenset()
        (cred, cred_again), (write, write_again) = asks
        ask = _seed(tmp_path / "work")["permissions"]["ask"]
        assert {*cred, *cred_again, *write, *write_again} <= set(ask)


class TestWriteProtectedTargets:
    """The real target builder, against a fake home and override roots under ``tmp_path``."""

    @pytest.fixture
    def home(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        for env in ("CLAUDE_HOME", "KIROCREW_OS_HOME"):
            monkeypatch.delenv(env, raising=False)
        roots = {}
        for env in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "KIRO_HOME", "KIROCREW_HOME"):
            roots[env] = tmp_path / env.lower()
            roots[env].mkdir()
            monkeypatch.setenv(env, str(roots[env]))
        return home.resolve(), {env: root.resolve() for env, root in roots.items()}

    def test_each_row_follows_its_home_override(self, home):
        home_dir, roots = home
        targets = set(security.write_protected_home_targets())

        expected = {
            home_dir / ".kiro" / "agents",
            home_dir / ".claude" / "settings.json",
            home_dir / ".codex" / "config.toml",
            home_dir / ".kiro" / "crew" / "config.json",
            roots["CLAUDE_CONFIG_DIR"] / "settings.json",
            roots["CLAUDE_CONFIG_DIR"] / "settings.local.json",
            roots["CODEX_HOME"] / "config.toml",
            roots["KIRO_HOME"] / "agents",
            roots["KIRO_HOME"] / "settings" / "mcp.json",
            roots["KIRO_HOME"] / "mates" / "agents",
            roots["KIROCREW_HOME"] / "config.json",
            roots["KIROCREW_HOME"] / "config.local.json",
        }
        assert {str(p) for p in expected} <= targets
        # The live rows stay out: kiro-cli's permission rules are fenced only while
        # their opt-in is on, so two sessions could otherwise build different sets.
        assert str(roots["KIRO_HOME"] / "settings" / "permissions.yaml") not in targets
        assert str(home_dir / ".kiro" / "settings" / "permissions.yaml") not in targets
        # Every target is one the write floor refuses.
        for target in targets:
            assert security.sensitive_write_path_refusal(target) is not None, target
        # No read+write credential row leaks into the write-only set.
        assert str(home_dir / ".aws") not in targets

    def test_the_default_credential_set_is_unchanged(self, home):
        home_dir, roots = home
        default = security.sandbox_credential_targets()

        # Under KIRO_HOME the default set holds KAS's key store and none of kiro-cli's
        # write-only rows.
        kiro_home = [t for t in default if t.startswith(str(roots["KIRO_HOME"]) + os.sep)]
        assert kiro_home == [str(roots["KIRO_HOME"] / "keys")]
        assert not set(default) & set(security.write_protected_home_targets())
        assert str(home_dir / ".aws") in default

    def test_the_default_set_is_every_row_under_both_homes_and_its_re_anchors(self, home):
        home_dir, roots = home
        default = set(security.sandbox_credential_targets())

        # Each read+write row under the home and under the crew home's override,
        # and none of the write-only rows.
        rows = security.sensitive_home_dirs()
        assert {str(home_dir.joinpath(*row.split("/"))) for row in rows} <= default
        assert str(roots["KIROCREW_HOME"] / "security_policy.json") in default
        assert str(home_dir / ".kiro" / "agents") not in default
        assert str(roots["CODEX_HOME"] / "config.toml") not in default

    def test_an_excluded_kas_leaf_stays_excluded(self, home):
        _home_dir, roots = home
        keys = ".kiro/keys"
        assert keys in security.sensitive_home_dirs()

        excluded = security.sandbox_credential_targets((keys,))

        assert not any(t.endswith(os.sep + "keys") for t in excluded)
        assert str(roots["KIRO_HOME"] / "keys") in security.sandbox_credential_targets()


def _rule_name(rule: str) -> str:
    """The name a project rule fences, as a ``/``-separated relative path."""
    assert rule.startswith("Edit(//**/") and rule.endswith(")"), rule
    return rule[len("Edit(//**/") : -1].removesuffix("**")


class TestProjectConfigAskRules:
    """A project's own harness config and MCP files ask in any folder, by name."""

    def test_one_rule_per_entry_after_the_home_rules(self):
        rules = list(_claude_write_ask_rules())

        assert rules == _WRITE_ASKS
        entries = (*native_allow_stores.PROJECT_ALLOW_STORES, *project_mcp_files.PROJECT_MCP_FILES)
        assert len(_PROJECT_WRITE_ASKS) == len(entries)
        assert not any(rule.startswith("Read(") for rule in rules)

    def test_every_entry_of_both_tuples_has_a_rule(self, monkeypatch):
        monkeypatch.setattr(
            native_allow_stores, "PROJECT_ALLOW_STORES", ("kc-store.json", ".kc-store/")
        )
        monkeypatch.setattr(project_mcp_files, "PROJECT_MCP_FILES", ("kc/mcp.json",))

        assert list(_claude_write_ask_rules()) == [
            *_HOME_WRITE_ASKS,
            "Edit(//**/kc-store.json)",
            "Edit(//**/.kc-store/**)",
            "Edit(//**/kc/mcp.json)",
        ]

    def test_a_windows_separator_becomes_a_slash(self, monkeypatch):
        # On Windows the kiro-cli project MCP file is joined with ``\\``, a gitignore escape.
        windows = ntpath.join(".kiro", "settings", "mcp.json")
        monkeypatch.setattr(project_mcp_files, "PROJECT_MCP_FILES", (windows, ".mcp.json"))

        rules = _claude_write_ask_rules()

        assert "\\" in windows
        assert rules[-2:] == ("Edit(//**/.kiro/settings/mcp.json)", "Edit(//**/.mcp.json)")
        assert not any("\\" in rule for rule in rules)

    def test_the_names_carry_no_pattern_character(self):
        names = [_rule_name(rule) for rule in _claude_write_ask_rules() if "//**/" in rule]

        assert len(names) == len(_PROJECT_WRITE_ASKS)
        for name in names:
            assert not _GITIGNORE_PATTERN_CHARS.search(name), name

    def test_the_seed_carries_them(self, tmp_path):
        client = _client(tmp_path, permission_mode="auto")
        _seeded(client)

        ask = _seed(tmp_path)["permissions"]["ask"]
        assert ask[-len(_PROJECT_WRITE_ASKS) :] == _PROJECT_WRITE_ASKS


class TestProjectConfigRulesMatchTheFloor:
    """Each project rule's name, wherever it sits, is a write the floor refuses."""

    @pytest.fixture
    def home(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        (home / "proj").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        for env in ("CLAUDE_HOME", "KIROCREW_OS_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            monkeypatch.delenv(env, raising=False)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
        monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
        return home.resolve()

    @pytest.mark.parametrize(
        "folder", ["proj", "proj/a/b", "other", "."], ids=["work", "deeper", "beside", "above"]
    )
    def test_each_rule_name_is_refused_in_any_folder(self, home, folder):
        names = [_rule_name(rule) for rule in _claude_write_ask_rules() if "//**/" in rule]

        assert names
        for name in names:
            target = home.joinpath(
                folder, *name.split("/"), "kc-probe" if name.endswith("/") else ""
            )
            refusal = security.sensitive_write_path_refusal(str(target), str(home / "proj"))
            assert refusal is not None, target

    def test_every_floor_entry_has_a_rule(self, home):
        names = {_rule_name(rule) for rule in _claude_write_ask_rules() if "//**/" in rule}

        for entry in (
            *native_allow_stores.PROJECT_ALLOW_STORES,
            *project_mcp_files.PROJECT_MCP_FILES,
        ):
            assert entry.replace("\\", "/") in names, entry


@pytest.mark.parametrize("budget", [120_000, 12_000])
def test_past_the_budget_a_session_keeps_every_write_ask_the_set_without_the_new_rows_keeps(
    monkeypatch, budget
):
    """Around each size where a cut starts to fit, the write asks a session keeps hold every
    one the same session would keep with the rows cut first removed from its set
    (``native_allow_stores.ASK_CUT_FIRST_*``), through that set's own cuts."""
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", budget)
    sessions = (_cut_first_session(with_new=True), _cut_first_session(with_new=False))
    edges = {
        _largest_size_for(session, cut, budget)
        for session in sessions
        for cut, _ in [(set(), None), *_ask_cuts(_own_ask_sets(session), lambda: None)]
    }
    sizes = sorted({n for edge in edges for n in (edge - 1, edge, edge + 1) if n >= 0})

    assert len(sizes) > 6
    for size in sizes:
        assert _kept(sessions[1], size) <= _kept(sessions[0], size), size


@pytest.mark.parametrize("budget", [120_000, 12_000])
def test_a_later_cut_that_leaves_out_the_rows_cut_first_says_so(monkeypatch, caplog, budget):
    """The cut after the rows cut first, which also drops the other rules' repeats, logs the
    rows' warning once, as the cut that drops only them does; main's cut there logs none."""
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", budget)
    session = _cut_first_session(with_new=True)
    cuts = _ask_cuts(_own_ask_sets(session), lambda: None)
    third = cuts[2][0]

    with caplog.at_level(logging.WARNING):
        kept = _kept(session, _largest_size_for(session, third, budget))

    assert kept == set(session._claude_write_asks) - third
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == [
        "the write-protected ask rules would make this claude session's options too "
        "long for the command line, so its options go without those cut first"
    ]


def _cut_first_session(*, with_new: bool) -> types.SimpleNamespace:
    """A session whose home has two spellings: 40 old rows, 10 rows cut first (or none),
    20 credential asks. Without them it is the set main's cuts run on."""
    home, again = "//home/u", "//data/home/u"
    pairs = [("old", 40), ("new", 10 if with_new else 0)]
    write = [
        f"Edit({h}/{name}{i}{s})"
        for name, count in pairs
        for h in (home, again)
        for i in range(count)
        for s in ("", "/**")
    ]
    return types.SimpleNamespace(
        _claude_credential_asks=tuple(f"Read({home}/cred{i})" for i in range(20)),
        _claude_write_asks=tuple(write),
        _claude_respelled_asks=frozenset(r for r in write if r.startswith(f"Edit({again}")),
        _claude_write_asks_cut_first=frozenset(r for r in write if "/new" in r),
    )


def _settings_of(size: int) -> dict:
    return {"permissions": {"allow": ["Bash(" + "a" * size + ")"]}}


def _largest_size_for(session, cut, budget: int) -> int:
    """The largest user rule at which the session's asks less *cut* still fit *budget*."""
    rules = (*session._claude_credential_asks, *session._claude_write_asks)
    ask = json.dumps([r for r in rules if r not in cut], separators=(",", ":"))
    base = len(json.dumps(_settings_of(0), separators=(",", ":")))
    return budget - base - len(',"ask":') - len(ask)


def _kept(session, size: int) -> set[str]:
    carried = client_claude_file_asks._carry_own_file_asks(
        session,
        _settings_of(size),
        client_claude_session._fits_credential_ask_argv_budget,
        lambda: None,
    )
    return set(carried["permissions"].get("ask") or ()) & set(session._claude_write_asks)
