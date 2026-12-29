"""The settings files that keep agent specs from being rebuilt, for the person who can fix them.

:func:`kiro_crew.agent_parts.spec_build._load_crew_config` raises on a ``config.json`` or an
``agent.json`` that is there but cannot be used, and the rebuild keeps each spec it would have
built from the file. ``kirocrew setup``, ``kirocrew doctor`` and the bell name the file here.
"""

from __future__ import annotations

from kiro_crew import agent as agent_mod


def unusable_settings_files() -> list[agent_mod.CrewConfigUnreadable]:
    """What is wrong with ``config.json`` and ``agent.json``, one per unusable file.

    ``str()`` of each names the file and the fix, never text from the file. BLOCKING: reads
    both files.
    """
    found: list[agent_mod.CrewConfigUnreadable] = []
    for path in (agent_mod._mc_config_path(), agent_mod._user_overrides_path()):
        try:
            agent_mod._load_crew_config(path)
        except agent_mod.CrewConfigUnreadable as exc:
            found.append(exc)
    return found


def unusable_agent_overrides() -> agent_mod.CrewConfigUnreadable | None:
    """What is wrong with ``agent.json``, or ``None``. BLOCKING: reads the file."""
    path = str(agent_mod._user_overrides_path())
    return next((exc for exc in unusable_settings_files() if exc.path == path), None)
