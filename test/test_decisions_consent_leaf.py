"""The consent file and the decisions log beside it are sealed from the agent.

What the file holds, who reads it and who writes it is in ``test_decisions_consent.py``.
"""

from __future__ import annotations

import pytest

from kiro_crew.decisions import consent


@pytest.fixture
def keystone(tmp_path, monkeypatch):
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    return path


class TestTheLogIsSealedToo:
    """Sealing the GRANT and leaving the RECORD writable would be half a control.

    An agent that cannot switch the seam on can still append a ``kind="feedback"``
    line -- the exact shape ``log.build_feedback_row`` produces -- and the owner's
    summary would count a verdict nobody gave. The directory is read-only in every
    sandbox mode for that reason, and pre-created so an install that has never
    sampled a decision does not leave the name creatable.
    """

    def test_the_log_directory_is_mounted_read_only(self):
        from kiro_crew import sandbox

        assert "decisions" in sandbox._CREW_READONLY_LEAVES

    def test_the_log_directory_is_fenced_on_the_agent_file_tool_path_too(self):
        """The sandbox layer covers a shell; this one covers the file-edit tool.

        The sandbox is one enforcement point and not every host has it, while the file
        tool is present on all of them -- so the sandbox mount alone leaves the forged
        verdict reachable wherever the OS sandbox is absent or off. WRITE-protected
        rather than sensitive: reading the rows is the point of recording them, and the
        gateway's own writer opens the file directly without passing this gate.
        """
        from kiro_crew.security.paths import write_protected_home_paths

        entries = write_protected_home_paths()
        assert any(entry.endswith("/decisions") for entry in entries), entries

    def test_the_log_directory_stays_readable_through_the_tools(self):
        """A record nobody may read is a record nobody can be shown."""
        from kiro_crew.security.paths import is_sensitive_path

        assert is_sensitive_path("~/.kiro/crew/decisions") is False
        assert is_sensitive_path("~/.kiro/crew/decisions/decisions-20260919.jsonl") is False

    def test_it_is_pre_created_so_an_absent_directory_is_not_skipped(self):
        """A mount cannot target a path that does not exist, and an install that has
        never sampled a decision has no log directory -- which is precisely the
        state in which the name is creatable from inside the sandbox."""
        from kiro_crew import sandbox

        assert "decisions" in sandbox._CREW_PRECREATE_READONLY_DIR_LEAVES

    def test_it_is_pre_created_as_a_DIRECTORY_not_a_file(self):
        """A regular file at that name is worse than an absent one: the gateway's
        own log directory could not then be created there."""
        from kiro_crew import sandbox

        assert "decisions" not in sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES

    def test_the_seal_is_by_NAME_so_a_planted_symlink_cannot_stand_in(self):
        """A resolving symlink is followed by the mount, which would seal a target
        the governed party chose and leave the lexical name replaceable -- so the
        anti-forgery seal would be satisfied by a link rather than by the log."""
        from kiro_crew import sandbox

        assert "decisions" in sandbox._CREW_NOFOLLOW_READONLY_DIR_LEAVES

    def test_the_grant_is_sealed_as_well(self):
        """Both halves, so neither can be read as sufficient on its own."""
        from kiro_crew import sandbox

        assert "decisions_consent.json" in sandbox._CREW_READONLY_LEAVES


class TestTheLeafIsAKeystone:
    def test_the_path_is_the_named_leaf_under_the_data_home(self, keystone):
        assert consent.consent_path() == keystone
        assert keystone.name == "decisions_consent.json"

    def test_fenced_on_the_agent_file_tool_path(self):
        from kiro_crew.security.paths import _CREW_SECRET_LEAVES, is_sensitive_path

        assert "decisions_consent.json" in _CREW_SECRET_LEAVES
        assert is_sensitive_path("~/.kiro/crew/decisions_consent.json") is True

    def test_mounted_read_only_and_pre_created_in_the_sandbox(self):
        from kiro_crew import sandbox

        assert "decisions_consent.json" in sandbox._CREW_READONLY_LEAVES
        assert "decisions_consent.json" in sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES

    def test_config_json_carries_no_switch(self):
        """The other half of the design: nothing agent-writable stands in for it."""
        from dataclasses import fields

        from kiro_crew.config.sections import DecisionsConfig
        from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

        assert "enabled" not in {f.name for f in fields(DecisionsConfig)}
        assert "decisions.enabled" not in _EDITABLE_CONFIG
