"""Keystone state with every built-in denied-command rule turned on.

Every built-in rule ships off, so a test about how a rule is MATCHED, routed or
reported (rather than about the default) starts from an owner who turned the
rows on. ``ALL_ON`` is that ``enabled_ids`` list.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import security
from kiro_crew.hooks import HookManager, HooksConfig

ALL_ON: list[str] = [r.id for r in security.BUILTIN_DENIED_RULES]


def config_with_builtins_on(**fields: Any) -> HooksConfig:
    """A ``HooksConfig`` whose owner turned on every built-in rule (plus *fields*)."""
    fields.setdefault("denied_commands_enabled_ids", list(ALL_ON))
    return HooksConfig(**fields)


def manager_with_builtins_on(**fields: Any) -> HookManager:
    """A ``HookManager`` over :func:`config_with_builtins_on`."""
    return HookManager(config_with_builtins_on(**fields))


def keystone_with_builtins_on(monkeypatch: Any, **state: Any) -> None:
    """Make the keystone read as an owner who turned on every built-in rule.

    For a surface that reads ``denied_commands.json`` itself (script hooks, cron
    vetting, the transport floor) rather than a ``HookManager`` a test builds.
    """
    from kiro_crew import hooks

    state.setdefault("enabled_ids", list(ALL_ON))
    monkeypatch.setattr(hooks, "load_denied_commands_state", lambda: dict(state))
