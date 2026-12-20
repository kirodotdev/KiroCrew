"""Whether governance lets a session read a path, for a read the gateway does itself.

A read the gateway performs outside the agent's sandbox on a path the agent named
never passes the PreToolUse gate's ``filesystem.read`` judgement, because that gate
reads paths only from ``platform.tool_paths.TARGET_PATH_KEYS``. Each such reader asks
here instead, so the operator's POLICY ∩ PROFILE ceiling holds for it too.
"""

from __future__ import annotations


def read_permitted(session_key: str, agent: str, app: str, path: str) -> bool:
    """Whether governance lets *session_key* (its slot's *agent* and *app*) read *path*.

    Fail-closed: a ceiling that cannot be evaluated denies. Blocking.
    """
    from kiro_crew.platform.governance_profiles import governance_permits

    try:
        decision = governance_permits(
            "filesystem.read",
            path,
            session_key=session_key,
            agent=agent,
            app=app,
            log_warning=False,
            fail_closed=True,
        )
    except Exception:  # noqa: BLE001 - unevaluable denies
        return False
    return bool(getattr(decision, "permitted", False))
