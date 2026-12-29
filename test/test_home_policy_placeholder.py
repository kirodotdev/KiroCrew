"""The placeholder policy file means "no policy" to every reader, and nothing else does.

On Linux the sandbox launcher creates an absent ``security_policy.json`` in advance with
``home_policy_placeholder.PLACEHOLDER``. Each reader here answers for the created file as
it answers for a missing one, and enforces a policy an operator writes over it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

import pytest

from kiro_crew import home_policy_placeholder as placeholder
from kiro_crew.home_policy_placeholder import PLACEHOLDER, holds_exactly, is_placeholder
from kiro_crew.platform import context as context_module
from kiro_crew.platform import governance

LEAF = "security_policy.json"
_REPO = Path(__file__).resolve().parents[1]
_POLICY = {
    "version": 1,
    "boot": {},
    "capabilities": {"browse": {"enabled": False}},
}


@pytest.fixture(name="home")
def home_fixture(tmp_path, monkeypatch):
    """An own data home, no other policy tier, and no composed ceiling left over."""
    home = tmp_path / "relocated home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    for name in ("KIROCREW_SECURITY_POLICY", "KIROCREW_POLICY_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(governance, "last_composed_ceiling", lambda: None)
    yield home
    context_module.reset_context()


class TestTheCheck:
    def test_exact_bytes_match(self, tmp_path):
        path = tmp_path / LEAF
        path.write_bytes(PLACEHOLDER)
        assert is_placeholder(path) and is_placeholder(str(path))

    @pytest.mark.parametrize(
        "content",
        [
            b"",
            b"{}\n",
            PLACEHOLDER + b"\n",
            PLACEHOLDER[:-1],
            PLACEHOLDER.replace(b"1", b"2", 1),
            json.dumps(json.loads(PLACEHOLDER)).encode(),
        ],
    )
    def test_any_other_content_does_not(self, tmp_path, content):
        path = tmp_path / LEAF
        path.write_bytes(content)
        assert not is_placeholder(path)

    def test_a_missing_file_or_a_folder_does_not(self, tmp_path):
        assert not is_placeholder(tmp_path / LEAF)
        assert not is_placeholder(tmp_path)
        assert not is_placeholder("bad\0name")

    @pytest.mark.skipif(os.name == "nt", reason="needs POSIX links and pipes")
    def test_a_link_or_a_pipe_does_not(self, tmp_path):
        (tmp_path / "real").write_bytes(PLACEHOLDER)
        (tmp_path / "link").symlink_to(tmp_path / "real")
        os.mkfifo(tmp_path / "pipe")
        assert not is_placeholder(tmp_path / "link")
        assert not is_placeholder(tmp_path / "pipe")

    def test_a_file_that_grows_while_it_is_read_does_not(self, tmp_path, monkeypatch):
        path = tmp_path / LEAF
        path.write_bytes(PLACEHOLDER)
        real = os.fstat

        def grow(fd):
            info = real(fd)
            with open(path, "ab") as handle:
                handle.write(b" ")
            return info

        monkeypatch.setattr(placeholder.os, "fstat", grow)
        assert not holds_exactly(path, PLACEHOLDER)


class TestTheDocument:
    def test_a_build_that_does_not_know_it_reads_an_empty_policy(self):
        """Parsed as an ordinary file it is valid, names no scope and requires nothing."""
        ceiling = governance.parse_policy(json.loads(PLACEHOLDER))
        requires_nothing = {"require_sandbox": False, "fail_closed": False}
        empty = governance.parse_policy({"version": 1, "boot": requires_nothing})
        assert not ceiling.controls
        assert ceiling == empty

    def test_it_says_what_it_is(self):
        assert "replace it to set one" in json.loads(PLACEHOLDER)["description"]

    def test_the_desktop_app_is_tested_with_the_same_document(self):
        source = (_REPO / "website/electron/test/update-on-quit.test.js").read_text(
            encoding="utf-8"
        )
        found = re.search(r"const POLICY_PLACEHOLDER = `(.*?)`;", source, re.DOTALL)
        assert found and found.group(1).encode() == PLACEHOLDER


@pytest.mark.parametrize("created", (False, True), ids=("no file", "created file"))
class TestNoPolicyStaysNoPolicy:
    @pytest.fixture(autouse=True)
    def _file(self, home, created):
        if created:
            (home / LEAF).write_bytes(PLACEHOLDER)

    def test_the_loader_and_the_restart_check(self, home):
        from kiro_crew.dashboard.handlers import updates_apply

        assert governance.load_security_policy() is None
        assert governance._read_home_policy() == (None, None, home / LEAF)
        assert updates_apply._home_policy_refusal() is None

    def test_an_edition_with_its_own_policy_keeps_it(self):
        ceiling = governance.load_security_policy(bundled_loader=lambda: dict(_POLICY))
        assert ceiling is not None and ceiling.tier == governance.TIER_BUNDLED

    def test_an_lts_build_still_needs_its_central_policy(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.edition.EDITION", "lts")
        with pytest.raises(governance.PlatformCompositionError) as refused:
            governance.load_security_policy()
        assert LEAF not in str(refused.value)

    def test_the_dashboard_and_the_cli(self, capsys):
        from kiro_crew.cli_commands_security import _policy
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.handlers.security_governance_policy import (
            build_governance_policy_snapshot,
        )
        from kiro_crew.platform.bootstrap import build_default_context

        context_module.set_context(build_default_context(KiroCrewConfig.load()))
        snapshot = build_governance_policy_snapshot()
        assert snapshot["has_policy"] is False and snapshot["version"] is None
        _policy(argparse.Namespace(policy_action="show"))
        assert "No enterprise security policy is active" in capsys.readouterr().out


class TestAnOperatorPolicyIsEnforced:
    def _browse_is_off(self) -> bool:
        ceiling = governance.load_security_policy()
        assert ceiling is not None and ceiling.tier == governance.TIER_HOME
        return ceiling.controls["capabilities.browse"].enabled is False

    def test_written_into_the_created_file(self, home):
        (home / LEAF).write_bytes(PLACEHOLDER)
        assert governance.load_security_policy() is None
        (home / LEAF).write_text(json.dumps(_POLICY), encoding="utf-8")
        assert self._browse_is_off()

    def test_moved_over_the_created_file(self, home):
        (home / LEAF).write_bytes(PLACEHOLDER)
        assert governance.load_security_policy() is None
        (home / "new.json").write_text(json.dumps(_POLICY), encoding="utf-8")
        os.replace(home / "new.json", home / LEAF)  # rename-ok: fresh tmp dir, no open handle
        assert self._browse_is_off()

    def test_a_document_that_is_no_policy_still_refuses(self, home):
        (home / LEAF).write_bytes(PLACEHOLDER[:-4])
        with pytest.raises(governance.PlatformCompositionError):
            governance.load_security_policy()


def test_a_named_policy_file_with_no_policy_in_it_is_refused(home, monkeypatch):
    """``KIROCREW_SECURITY_POLICY`` promises a policy, so it refuses as for a missing file."""
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(home / LEAF))
    refusals = []
    for content in (None, PLACEHOLDER):
        if content is not None:
            (home / LEAF).write_bytes(content)
        with pytest.raises(governance.PlatformCompositionError) as refused:
            governance.load_security_policy()
        refusals.append(str(refused.value))
    assert refusals[0] == refusals[1]


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX links")
def test_a_link_to_the_created_file_is_refused_the_same_way(home, monkeypatch, tmp_path):
    (home / LEAF).write_bytes(PLACEHOLDER)
    link = tmp_path / "fleet.json"
    link.symlink_to(home / LEAF)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(link))
    with pytest.raises(governance.PlatformCompositionError, match="No such file"):
        governance.load_security_policy(bundled_loader=lambda: dict(_POLICY))
