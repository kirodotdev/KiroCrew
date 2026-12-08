"""The names a spec hook's tool matcher meets for one tool call.

A spec hook's matcher is written in kiro-cli's tool names and kinds, and a harness
names its calls in its own vocabulary. So a call is given the kiro-cli names it
answers to (:func:`spec_hook_tool_names`) and the kinds those names belong to
(:func:`spec_hook_kind_names`) before a matcher is tried against it.

These live here, not in :mod:`kiro_crew.agent_sdk.spec_hooks`, to keep that module
under its line cap; they are re-exported from it for the modules that import them
there.
"""

from __future__ import annotations

from collections.abc import Sequence


def spec_hook_kind_names(names: Sequence[str], *, mcp_server: str) -> tuple[str, ...]:
    """The kind names a spec hook matcher also meets for a call known by *names*.

    *names* are the call's trusted names (the harness's, its canonical identity,
    its ``@server/tool`` forms). One call can carry more than one reading: opencode's
    fused ``apply_patch`` is a native tool and a ``<server>_<tool>`` split at once,
    so each reading adds its own kinds and none is dropped.

    * An MCP reading (*mcp_server*, an ``@server/tool`` or a ``mcp__`` name) adds
      the ``@mcp`` tag, and ``@<server>`` for each server named.
    * A built-in reading adds ``@builtin``, ``@builtin/<name>`` for each name, and
      each :data:`kiro_crew.acp.kas_permissions.SPEC_HOOK_TOOL_TAGS` tag that
      selects one of the names, so ``read`` meets ``grep`` as on kiro-cli. With no
      MCP reading every name is built-in; with a trusted *mcp_server* none is;
      beside an unconfirmed split, only a name a tool table spells counts, so an
      MCP tool's bare name is not taken for a built-in.

    For spec hooks only: a Hooks-page hook keeps the names it always had.
    """
    # circular import: see spec_hooks._matcher_names_a_kas_tool.
    from kiro_crew.acp.harness_tool_names import HARNESS_TOOL_MATCH_VOCABULARY
    from kiro_crew.acp.kas_permissions import KAS_TOOL_MATCH_VOCABULARY, SPEC_HOOK_TOOL_TAGS

    present = [n for n in names if n]
    mcp_forms = [n for n in present if n.startswith("@") or n.lower().startswith("mcp__")]
    servers = [mcp_server] if mcp_server else []
    servers += [n[1:].split("/", 1)[0] for n in mcp_forms if n.startswith("@") and "/" in n]
    is_mcp = bool(servers or mcp_forms)
    out: list[str] = []
    if is_mcp:
        out += [*(f"@{server}" for server in servers if server), "@mcp"]
    # A server the harness named is trusted: the call is that server's tool, and its
    # bare name is not a built-in. Only a split the harness did not confirm (a fused
    # opencode title) keeps a built-in reading too.
    plain = [] if mcp_server else [n for n in present if n not in mcp_forms]
    if is_mcp:
        vocabulary = KAS_TOOL_MATCH_VOCABULARY | HARNESS_TOOL_MATCH_VOCABULARY
        plain = [n for n in plain if n in vocabulary]
    if plain:
        lowered = {n.lower() for n in plain}
        tags = [tag for tag, tools in SPEC_HOOK_TOOL_TAGS.items() if lowered.intersection(tools)]
        out += ["@builtin", *(f"@builtin/{n}" for n in plain), *tags]
    return tuple(dict.fromkeys(out))


def spec_hook_tool_names(tool_id: str) -> tuple[str, ...] | None:
    """The names a spec hook's tool matcher meets for a call the harness named ``tool_id``.

    A goose or opencode id is qualified by its backend (``goose#shell``) and read
    through that backend's table
    (:func:`kiro_crew.acp.harness_tool_names.harness_tool_match_names`); any other id
    is KAS's own, read through
    :func:`kiro_crew.acp.kas_permissions.kas_tool_match_names`. Both are read through
    this module because application code reaches the ACP layer only via
    ``agent_sdk``. ``None`` when the harness named no tool, so the caller keeps
    matching on the call's title, as for a Hooks-page hook, rather than treating
    the hook as not applying.
    """
    if not tool_id:
        return None
    # circular import: the ACP layer imports the config loader, which sits below
    # this module; resolved at call time like the other driver seams here.
    from kiro_crew.acp.harness_tool_names import harness_tool_match_names
    from kiro_crew.acp.kas_permissions import kas_tool_match_names

    harness_names = harness_tool_match_names(tool_id)
    if harness_names is not None:
        return harness_names
    return kas_tool_match_names(tool_id)
