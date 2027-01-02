"""The text of the project hooks notice row: whether a folder's hooks run, why its tool
calls are blocked, and what a click on the row leads to. ``turn_spec_hooks`` posts it."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_turn.turn_spec_hooks import (
        PROJECT_HOOKS_NOTICE_KIRO_CLI,
        PROJECT_HOOKS_NOTICE_OFF,
        PROJECT_HOOKS_NOTICE_ON,
    )


def _project_hooks_notice_text(agent: str, state_: str, path: str) -> str:
    # State first, then who supplies the checks, where they live and what they
    # do, in one term, "project hooks", so the owner can decide before choosing.
    # *path* is the agent file, .kiro/hooks, or both joined by " and " (a plural subject).
    verb = "give" if path.endswith(" and .kiro/hooks") else "gives"
    source = (
        f"This repo's {path} {verb} agent {agent} checks that run as "
        "commands on this computer before and after its tool calls and around your messages."
    )
    if state_ == PROJECT_HOOKS_NOTICE_KIRO_CLI:
        return (
            f"ℹ Project hooks are running because you trusted this folder in kiro-cli. {source} "
            "Turn off stops them in Kiro Crew only; kiro-cli's trust is unchanged."
        )
    if state_ == PROJECT_HOOKS_NOTICE_ON:
        return f"ℹ Project hooks are running because you turned them on for this folder. {source}"
    return (
        f"ℹ Project hooks are off for this folder. {source} Open Show commands to read them first."
    )


def _project_hooks_blocked_text(path: str, reason: str = "") -> str:
    """The row for a folder that is on but blocked: *path* (relative to the folder)
    could not be read, for *reason* (the operating system's own short reason, or
    ``""``), so its tool calls are refused until the file reads again."""
    from kiro_crew.project_hooks_consent import CONSENT_RECORD

    if path == CONSENT_RECORD:
        return _project_hooks_record_text()
    cause = f": {reason}" if reason else ""
    return (
        f"ℹ Kiro Crew can't read {path}{cause}. Tool calls here are blocked until it can. "
        "kiro-cli is not affected."
    )


def _project_hooks_record_text() -> str:
    """The row for a block whose cause is Crew's own consent record: no click can
    save while it does not read (``set_choice`` reads it first), so the row names
    the file to delete and what a delete does, and offers no Turn on or off.

    After the delete every folder has no Crew choice: one trusted in kiro-cli runs
    its hooks again (``_decide`` falls back to that trust), every other one is off
    and asks for a Turn on.
    """
    from kiro_crew import project_hooks_consent

    return (
        "ℹ Blocked: Kiro Crew can't read its record of your hook choices. "
        f"Delete {project_hooks_consent.project_hooks_consent_path()} to start over. Each folder asks again, "
        "and a folder you trusted in kiro-cli runs its hooks again."
    )


def _project_hooks_saved_text(agent: str, state_: str, path: str) -> str:
    """The notice text for the state a successful click on a *state_* row leads to:
    Turn on from ``off`` leads to ``on``; Turn off from ``on`` or ``kiro_cli`` to ``off``."""
    after = (
        PROJECT_HOOKS_NOTICE_ON if state_ == PROJECT_HOOKS_NOTICE_OFF else PROJECT_HOOKS_NOTICE_OFF
    )
    return _project_hooks_notice_text(agent, after, path)
