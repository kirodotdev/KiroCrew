"""Whether a KAS engine release applies a client agent's own prompt.

KAS registers a client agent from ``customAgents`` and runs it on the ``prompt`` that
entry carries from 0.66.58 on; 0.66.43 dropped it. The relay is judged by the kiro-cli
that carries the engine (``harness.kas.KAS_AGENT_PROMPT_MIN_KIRO_CLI``, the release
that ships 0.66.58). Kiro Crew's own engine is that same ``@kiro/agent`` package,
installed from the pin with no kiro-cli around it, so it is judged by its own release.
"""

from __future__ import annotations

#: Oldest KAS release that applies a ``customAgents`` prompt
#: (``test/fixtures/acp_frames/kas/worker-kit-live.jsonl``).
KAS_AGENT_PROMPT_MIN_ENGINE: tuple[int, int, int] = (0, 66, 58)


def engine_applies_agent_prompt(version: str | None) -> bool:
    """Pure gate: does a KAS engine at *version* apply a client agent's prompt?

    True only for a readable version at or above :data:`KAS_AGENT_PROMPT_MIN_ENGINE`.
    An unknown version is False: the first message then keeps its own copy of the
    prompt, so the worst outcome is a repeat, never a missing persona.
    """
    from kiro_crew.mcp_hot_reload import parse_kiro_cli_version  # noqa: PLC0415

    parsed = parse_kiro_cli_version(version) if version else None
    return parsed is not None and parsed >= KAS_AGENT_PROMPT_MIN_ENGINE
