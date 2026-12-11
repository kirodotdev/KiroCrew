"""A session start refused on an unusable agent spec file says what to do about it.

An unreadable or damaged ``kirocrew.json`` failed every chat. On Kiro Agent the
refusal named only the read error ("onto KAS"); on Kiro CLI kiro-cli failed its own
load and the chat got no reply at all. Both now name the harness and add a remedy,
and the file is never rewritten for it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiro_crew.acp import kas_agents, spec_read_remedy
from kiro_crew.platform_compat import IS_WINDOWS

needs_posix_modes = pytest.mark.skipif(
    IS_WINDOWS or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="mode 000 denies the read only for a non-root POSIX user",
)


@pytest.fixture
def agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr("kiro_crew.agent.kiro_agents_dir_path", lambda: d)
    return d


def _spec(agents_dir: Path, text: str) -> Path:
    p = agents_dir / "kirocrew.json"
    p.write_text(text, encoding="utf-8")
    return p


def _projection_error(agents_dir: Path) -> kas_agents.KasAgentTranslationError:
    with pytest.raises(kas_agents.KasAgentTranslationError) as caught:
        kas_agents.load_agent_spec(agents_dir, "kirocrew")
    return caught.value


@needs_posix_modes
def test_an_unreadable_spec_names_kiro_agent_and_a_remedy(agents_dir: Path) -> None:
    p = _spec(agents_dir, '{"name": "kirocrew"}')
    p.chmod(0)
    try:
        err = _projection_error(agents_dir)
        msg = spec_read_refusal_text(err)
    finally:
        p.chmod(0o600)
    assert isinstance(err, kas_agents.AgentSpecFileError) and err.unreadable
    assert msg.startswith("cannot start agent 'kirocrew' on Kiro Agent: ")
    assert "onto KAS" not in msg
    assert "Fix the file's permissions" in msg
    assert p.read_text(encoding="utf-8") == '{"name": "kirocrew"}'


def spec_read_refusal_text(err: kas_agents.KasAgentTranslationError) -> str:
    return spec_read_remedy.spec_read_refusal("kirocrew", "Kiro Agent", err)


def test_a_damaged_spec_the_guard_keeps_says_what_the_guard_logs(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spec(agents_dir, "{ this is not json")
    monkeypatch.setattr(
        "kiro_crew.agent._decline_shared_agent_home",
        lambda audit=True: agents_dir / "kirocrew.json",
    )
    monkeypatch.setattr("kiro_crew.agent._in_linked_git_worktree", lambda path: False)
    msg = spec_read_refusal_text(_projection_error(agents_dir))
    assert "is not a valid spec" in msg
    assert f"remove the kirocrew*.json files under {agents_dir} and restart" in msg


def test_a_damaged_spec_a_worktree_gateway_keeps_points_at_a_main_clone(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A linked worktree is refused even an empty home, so deleting the specs cannot help.
    _spec(agents_dir, "{ this is not json")
    monkeypatch.setattr(
        "kiro_crew.agent._decline_shared_agent_home",
        lambda audit=True: agents_dir / "kirocrew.json",
    )
    monkeypatch.setattr("kiro_crew.agent._in_linked_git_worktree", lambda path: True)
    msg = spec_read_refusal_text(_projection_error(agents_dir))
    assert "Run Kiro Crew from a main clone or a regular install" in msg
    assert "kirocrew*.json" not in msg


def test_a_damaged_spec_the_guard_admits_gets_the_plain_remedy(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spec(agents_dir, "{ this is not json")
    monkeypatch.setattr("kiro_crew.agent._decline_shared_agent_home", lambda audit=True: None)
    msg = spec_read_refusal_text(_projection_error(agents_dir))
    assert "Fix the file's contents." in msg
    assert "kirocrew*.json" not in msg


def test_an_os_error_ending_in_a_period_is_not_doubled() -> None:
    # Windows: "... being used by another process." Red before: "process.. Fix".
    err = kas_agents.AgentSpecFileError(
        "agent spec x is unreadable: [WinError 32] used by another process.", unreadable=True
    )
    msg = spec_read_remedy.spec_read_refusal("other", "Kiro Agent", err)
    assert "process. Fix the file's permissions" in msg
    assert ".." not in msg


def test_any_other_projection_error_keeps_its_text() -> None:
    err = kas_agents.KasAgentTranslationError("boom")
    assert spec_read_refusal_text(err) == "cannot project agent 'kirocrew' onto KAS: boom"


def test_an_unreadable_spec_on_a_worktree_gateway_does_not_say_delete_it(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Deleting the file there loses it for good: nothing may write a new one.
    monkeypatch.setattr(
        "kiro_crew.agent._decline_shared_agent_home",
        lambda audit=True: agents_dir / "kirocrew.json",
    )
    monkeypatch.setattr("kiro_crew.agent._in_linked_git_worktree", lambda path: True)
    err = kas_agents.AgentSpecFileError("agent spec x is unreadable: denied", unreadable=True)
    msg = spec_read_refusal_text(err)
    assert "Fix the file's permissions" in msg
    assert "delete it" not in msg
    assert "Run Kiro Crew from a main clone or a regular install" in msg


@needs_posix_modes
def test_kiro_cli_refuses_an_unreadable_managed_spec(agents_dir: Path) -> None:
    p = _spec(agents_dir, '{"name": "kirocrew"}')
    p.chmod(0)
    try:
        msg = spec_read_remedy.managed_spec_refusal("kirocrew", "Kiro CLI")
    finally:
        p.chmod(0o600)
    assert msg is not None
    assert msg.startswith("cannot start agent 'kirocrew' on Kiro CLI: ")
    assert "is unreadable" in msg


def test_kiro_cli_refuses_a_damaged_managed_spec(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spec(agents_dir, "{ this is not json")
    monkeypatch.setattr("kiro_crew.agent._decline_shared_agent_home", lambda audit=True: None)
    msg = spec_read_remedy.managed_spec_refusal("kirocrew", "Kiro CLI")
    assert msg is not None and "is not a valid spec" in msg


@pytest.mark.skipif(IS_WINDOWS, reason="a symlink needs a privilege on Windows")
def test_kiro_cli_does_not_follow_a_linked_managed_spec(agents_dir: Path, tmp_path: Path) -> None:
    # The hardened reader judges a link's target; this check never reads through one.
    target = tmp_path / "elsewhere.json"
    target.write_text("{ this is not json", encoding="utf-8")
    (agents_dir / "kirocrew.json").symlink_to(target)
    assert spec_read_remedy.managed_spec_refusal("kirocrew", "Kiro CLI") is None


@pytest.mark.parametrize(
    ("agent", "text"),
    [("kirocrew", '{"name": "kirocrew"}'), ("kirocrew", None), ("other", "{bad")],
    ids=["valid", "absent", "not-managed"],
)
def test_kiro_cli_leaves_every_other_start_alone(
    agents_dir: Path, agent: str, text: str | None
) -> None:
    if text is not None:
        _spec(agents_dir, text)
    assert spec_read_remedy.managed_spec_refusal(agent, "Kiro CLI") is None
