"""The rejected ``agent.kiro_hooks_dir`` setting, for the Hooks page and ``kirocrew doctor``.

:func:`kiro_crew.agent.resolved_kiro_hooks_dir` reads the default folder in place of a
setting it rejects. This reports that decision without logging or auditing it again.
"""

from __future__ import annotations

from kiro_crew import agent as agent_mod


def rejected_kiro_hooks_dir() -> dict[str, str] | None:
    """The ``agent.kiro_hooks_dir`` in ``config.json`` that no hook is read from, or ``None``.

    ``path`` as written, ``code`` (``parent_segment``, else ``other``), ``reason`` as the
    log's warning says it, and ``read_from``, the folder read instead. BLOCKING: reads
    files. Returned UNREDACTED, like :func:`kiro_crew.agent.unsent_kiro_hook_rows`.
    """
    agent_cfg = agent_mod._load_json(agent_mod._mc_config_path()).get("agent")
    path = agent_cfg.get("kiro_hooks_dir") if isinstance(agent_cfg, dict) else None
    if not (isinstance(path, str) and path):
        return None
    _resolved, failure = agent_mod._kiro_hooks_dir_verdict(path)
    if failure is None:
        return None
    parent_segment = failure == agent_mod._PARENT_SEGMENT_REJECTION
    return {
        "path": path,
        "code": "parent_segment" if parent_segment else "other",
        "reason": failure,
        "read_from": str(agent_mod._DEFAULT_KIRO_HOOKS_DIR),
    }
