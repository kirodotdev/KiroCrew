"""The standing auto-approve declaration of ``agent``, read with its older spellings.

An owner of the :mod:`kiro_crew.config.sections` facade, layered above
:mod:`kiro_crew.config.sections_agent`, whose ``AgentConfig`` default it reads; it
never imports the facade.
"""

from __future__ import annotations

import logging

from kiro_crew.config.fields import field_default

logger = logging.getLogger("kiro_crew.config.loader")


def _read_skip_permissions(agent_data: dict) -> bool:
    """Read the standing auto-approve declaration, honouring older spellings.

    The key was renamed from ``yolo`` so the config itself warns about what it
    does. Canonical spelling is ``dangerously_skip_permissions`` — snake_case
    like every other key in this file, which is also what ``save()`` writes, so
    a save/load round-trip preserves it.

    Two other spellings are accepted on read, most-specific first:
    ``dangerouslySkipPermissions`` (the camelCase form used by other agent tools,
    so a config copied from one still works) and the legacy ``yolo`` (so no
    existing config silently loses auto-approve on upgrade).

    Requires a REAL ``bool``, not Python truthiness: a stringly-typed value
    from a templated/generated config — ``"false"``, ``"0"``, ``"no"``, or any
    other non-empty string a hand-edit or a config generator might write — is
    truthy in Python, so a bare ``bool(...)`` here would silently turn
    "explicitly disabled" into the standing, unattended tool-auto-approve
    grant this key controls. A non-bool value is never treated as an
    affirmative grant; it falls through to check the next spelling, then to
    ``False``. With no spelling present at all it reads the field's default.
    """
    malformed = False
    for key in ("dangerously_skip_permissions", "dangerouslySkipPermissions", "yolo"):
        if key in agent_data:
            value = agent_data[key]
            if isinstance(value, bool):
                return value
            # Once per disk read of the config files: ``load()`` runs this on every call.
            from kiro_crew.config.sections_agent_fields import _warn_agent_field_once

            _warn_agent_field_once(
                "agent.%s must be a real boolean, got %r — treating as unset",
                key,
                value,
            )
            malformed = True
    if malformed:
        return False
    from kiro_crew.config.sections_agent import AgentConfig

    return field_default(AgentConfig, "dangerously_skip_permissions")
