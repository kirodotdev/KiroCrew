"""The ``[TOOL NAMES]`` block: how this session's harness names and loads a tool.

Kiro Crew's instructions, skills and memory name MCP operations bare, and say
"load it as the ``[TOOL NAMES]`` block says" instead of naming a loader, because
each harness loads a deferred tool its own way:

* kiro-cli (``acp``) defers MCP specs behind its ``tool_search`` built-in, keyed
  by ``<server>::<tool>`` ids (``agent_sdk.tool_search``).
* KAS separates direct calls from executor IDs. Legacy loaders can ask for
  direct invocation using a bare name; that path needs the qualified-name
  fallback. Loaders that specify an executor instead supply its IDs, which must
  not be rewritten using the direct-call naming rule.
* Claude Code defers MCP tools behind its ``ToolSearch`` built-in, named
  ``mcp__<server>__<tool>`` (``test/fixtures/acp_frames/claude``).
* MiMo Code searches its deferred MCP catalog with ``mcp_tool_search``
  (``acp.harness_tool_names.HARNESS_UNASKED_TOOL_IDS``).
* Codex itself defers every MCP tool for a model that supports tool search, and
  lists its own ``tool_search`` in their place; for other models it lists them.
* Every other harness lists each mounted tool directly; Crew turns on no
  deferral there (``agent_sdk.backends_mcp.ACP_BACKENDS_TOOL_SEARCH_OVERLAY``,
  pi's ``exposure: "direct"``).

The provider-specific block reaches sessions at startup, including minimal runs,
and is sent again after compaction. A label this build does not know gets none.
"""

from __future__ import annotations

from kiro_crew.context_assembly import sections as _sections

#: Direct-call examples for an agent whose job-tool row holds a ``kirocrew-work`` tool
#: (the workers and the conductors). Every example teaches the direct-call SPELLING
#: only: none says its tool is mounted in a session, and none is a catalogue or
#: executor ID (:func:`_examples_for`).
_WORK_EXAMPLES: tuple[tuple[str, str], ...] = (
    ("kirocrew-work", "work_brief"),
    ("kirocrew-work", "work_report"),
    ("kirocrew-work", "work_ledger_record"),
)
#: The one example that every session's ``[Memory tools]`` pointer also sends it to.
#: With Tool Search on, KAS lists it direct only for an agent whose job-tool row holds
#: it (``agent_sdk.tool_search.JOB_TOOLS``), so any other agent's block says when it is
#: direct, when to load it first and when it is not there, instead of showing it as a
#: direct call.
_RECALL = ("kirocrew-core", "memory_recall")
_RECALL_LOAD_LINE = (
    "- `memory_recall` is a direct call only when your active tool definitions list it. "
    "Otherwise, when the current catalogue lists it, load it as below before its first "
    "call; when neither lists it, it is not available in this session.\n"
)


def _keeps_recall_direct(agent: str | None) -> bool:
    """Whether *agent*'s job-tool row keeps ``memory_recall`` direct on KAS.

    ``None`` is the default agent, as elsewhere in context assembly. No other row, and
    not the stand-in row of a custom agent, holds it, so whether such an agent sees it
    direct, deferred or not at all depends on its spec and the Tool Search setting.
    """
    from kiro_crew.agent_sdk.tool_search import JOB_TOOLS

    server, tool = _RECALL
    return f"{server}::{tool}" in JOB_TOOLS.get(agent or "kirocrew", ())


def _examples_for(agent: str | None) -> tuple[tuple[str, str], ...]:
    """The direct-call examples of *agent*'s KAS block, drawn from its job-tool row.

    ``None`` is the default agent, and an agent with no row of its own reads the
    custom agent row. A row that holds a ``kirocrew-work`` tool gets the three work
    examples; any other gets ``memory_recall`` where the row keeps it direct, else
    the row's first tool. That first tool is never ``spawn_run``: a focused sub-agent
    on the same agent reads this block, and its task says to create no agents unless it
    asks for them (``_SYSTEM_PREFIX``). So no example names a server the row lacks: the
    default agent and a custom agent mount no ``kirocrew-work``. The examples teach the
    spelling, not availability: a worker's row holds no ``work_ledger_record``.
    """
    from kiro_crew.agent_sdk.tool_search import CUSTOM_AGENT_JOB_TOOLS, JOB_TOOLS

    row = JOB_TOOLS.get(agent or "kirocrew", CUSTOM_AGENT_JOB_TOOLS)
    recall = (_RECALL,) if _keeps_recall_direct(agent) else ()
    if any(tool_id.startswith("kirocrew-work::") for tool_id in row):
        return _WORK_EXAMPLES + recall
    if recall:
        return recall
    first = next(tool_id for tool_id in row if tool_id != "kirocrew-core::spawn_run")
    server, _, tool = first.partition("::")
    return ((server, tool),)


def _examples(examples: tuple[tuple[str, str], ...]) -> str:
    from kiro_crew.agent_sdk.kas_tool_names import kas_mcp_tool_id

    spelled = [
        f"`{tool}` on `{server}` is `{kas_mcp_tool_id(server, tool)}`" for server, tool in examples
    ]
    if len(spelled) == 1:
        return spelled[0]
    return ", ".join(spelled[:-1]) + f", and {spelled[-1]}"


_OPENING = (
    "[TOOL NAMES]\n"
    "Kiro Crew's instructions, skills and memory use bare MCP operation names "
    "(`work_report`, `monitor_start`) as lookup hints. "
)
_CLOSING = "[End of tool names]\n\n"


def _kiro_cli_block() -> str:
    return (
        _OPENING + "On this harness (kiro-cli) call a tool by the name in your tool list.\n"
        "- With MCP Tool Search on, an MCP tool can be deferred: listed in the deferred-tool "
        "catalogue by `tool_id` (`<server>::<tool>`) but absent from your tool list. "
        "`A tool with the name '<name>' does not exist` means DEFERRED, not missing.\n"
        "- Load it with the `tool_search` built-in by exact id, "
        '`tool_search(tool_id="<server>::<tool>")` (for example '
        "`kirocrew-core::monitor_start`, `kirocrew-dashboard::session_create`), then repeat "
        "the original call. Prefer `tool_id`: a keyword `query` can score below the match "
        "threshold.\n"
        "- If the exact id still misses, the server is not mounted for this session; say "
        "so instead of trying other spellings.\n" + _CLOSING
    )


#: Claude Code's ``Agent`` starts a helper in the background unless it is told to wait,
#: and says a notification brings the result. A run of Crew's own ends with its turn, so
#: there the helper is stopped and nothing brings it.
_CLAUDE_RUN_HELPERS_LINE = (
    "- Pass `run_in_background: false` in every `Agent` call: your run ends with your "
    "turn, and a helper still running then is lost with its result. Several calls in one "
    "message run at the same time.\n"
)

#: A run told to start no helpers unless its task asks for them mounts no ``Agent``
#: (``client_claude_session._CLAUDE_SUBAGENT_WITHHELD``). Its parent has one and may name it
#: in the task; a child that finds none under that name does the helpers' work itself.
_CLAUDE_FOCUSED_HELPERS_LINE = (
    "- This run has no `Agent` tool. When your task tells you to start helpers, load "
    "`mcp__kirocrew-core__spawn_sub_agents`: it runs several at the same time and waits for "
    "their results.\n"
)


def _claude_helpers_line(session_key: str | None, spawns_forbidden: bool) -> str:
    """How a run on Claude Code starts helpers it gets the results of; ``""`` for a session
    that outlives its turn, where Claude Code's own instructions hold."""
    if not _sections.no_person_reads(session_key or ""):
        return ""
    return _CLAUDE_FOCUSED_HELPERS_LINE if spawns_forbidden else _CLAUDE_RUN_HELPERS_LINE


def _claude_code_block(helpers_line: str) -> str:
    return (
        _OPENING + "On this harness (Claude Code) an MCP tool is named "
        "`mcp__<server>__<tool>` (for example `mcp__kirocrew-work__work_report`).\n"
        "- Claude Code can defer MCP tools: a deferred tool is listed by name only and must "
        "be loaded before it is called.\n"
        "- Load it with the `ToolSearch` built-in, "
        '`query: "select:mcp__<server>__<tool>"` (several names comma-separated), then call '
        "it by that name. Copy the name from the deferred-tool list; a keyword query can "
        "miss.\n"
        "- `No such tool available: <name>` means DEFERRED, not missing (`browser` is "
        "`mcp__kirocrew-core__browser`): load it by its full name, then repeat the call by "
        "that name.\n"
        "- If no listed name matches, the server is not mounted for this session; say so "
        "instead of trying other spellings.\n" + helpers_line + _CLOSING
    )


def _mimocode_block() -> str:
    return (
        _OPENING + "On this harness (MiMo Code) call a tool by the name in your tool list; "
        "an MCP tool is named `<server>_<tool>`.\n"
        "- If an MCP tool is not in your list, search the deferred MCP catalogue with the "
        "`mcp_tool_search` built-in, then call it by the name it returns.\n" + _CLOSING
    )


def _codex_block() -> str:
    return (
        _OPENING + "On this harness (Codex) call a tool by the name in your tool list.\n"
        "- Codex can defer MCP tools: with some models none is in your list until you "
        "search for it, and `tool_search` is listed in their place.\n"
        "- If the tool you need is not listed and you have `tool_search`, call it with "
        "words from the tool's name (for example `dashboard save`), then call the tool it "
        "returns.\n"
        "- If the search returns no such tool, or you have no `tool_search`, the tool is "
        "not mounted for this session; say so instead of trying other spellings.\n" + _CLOSING
    )


def _direct_block() -> str:
    return (
        _OPENING + "On this harness every tool you can call is already in your tool list, "
        "so no loading step is needed: call the listed tool whose name carries that bare "
        "name. If none does, the tool is not mounted for this session.\n" + _CLOSING
    )


_WRITE_LIMIT_LINE = (
    "- File writes: on Windows, Kiro Crew prepares the session's project folder, its session "
    "scratch folder, this harness's state folders and its temp folder for writes. The user's "
    "approval cannot make a protected folder, such as the user's home folder, writable: the "
    "write fails with `Access is denied`. Do not try it another way: write the file in "
    "the project folder, then tell the user about this limit and that they can move the file "
    "themselves or pick another project folder for the chat.\n"
)


def windows_write_limit(backend: str | None) -> bool:
    """Whether *backend*'s sessions on this host run behind the Windows harness mask.

    A harness on the mask's table starts on native Windows behind the mask or not at
    all (``tool_gate.sandbox_floor_refusal``), so for a session that runs, the table
    answers without the blocking host probe.
    """
    # Function-local by the context_assembly owners' contract (memory-skills-hooks spec,
    # Context Builder): at module scope an owner imports only its sibling owners.
    from kiro_crew import platform_compat
    from kiro_crew.agent_sdk.tool_gate import WINDOWS_MASK_STATE_FOLDERS

    return platform_compat.IS_WINDOWS and backend in WINDOWS_MASK_STATE_FOLDERS


def tool_names_block(
    provider_type: str | None,
    agent: str | None = None,
    *,
    session_key: str | None = None,
    spawns_forbidden: bool = False,
) -> str:
    """The tool-calling guidance for the selected provider, otherwise ``\"\"``.

    A harness behind the Windows harness mask also reads which folders are prepared
    for its writes.

    On KAS it also follows *agent* (``None`` is the default agent), because KAS
    keeps an MCP tool direct per agent and the block names ``memory_recall``. A
    caller that mints or keeps the block for another agent's session passes it.

    On Claude Code it also follows the run: a sub-agent's or a workflow step's
    *session_key* ends with its turn, so such a run is told to wait for the helpers it
    starts. A run told to start none unless its task asks for them (*spawns_forbidden*)
    mounts no ``Agent`` and is told which tool starts them instead.

    ``""`` for an agent that mounts no tool (``agent_files.TOOL_LESS_AGENT_NAMES``).
    """
    from kiro_crew.agent_files import TOOL_LESS_AGENT_NAMES
    from kiro_crew.agent_sdk import backends as b
    from kiro_crew.agent_sdk.kas_tool_names import backend_of_provider_label

    if agent in TOOL_LESS_AGENT_NAMES:
        return ""

    builders = {
        b.ACP_BACKEND_KIRO: _kiro_cli_block,
        b.ACP_BACKEND_KAS: lambda: _kas_block(agent),
        b.ACP_BACKEND_CLAUDE: lambda: _claude_code_block(
            _claude_helpers_line(session_key, spawns_forbidden)
        ),
        b.ACP_BACKEND_MIMOCODE: _mimocode_block,
        b.ACP_BACKEND_CODEX: _codex_block,
        b.ACP_BACKEND_OPENCODE: _direct_block,
        b.ACP_BACKEND_PI: _direct_block,
        b.ACP_BACKEND_GOOSE: _direct_block,
        b.ACP_BACKEND_DEEPSEEK: _direct_block,
        b.ACP_BACKEND_COPILOT: _direct_block,
        b.ACP_BACKEND_STRANDS: _direct_block,
        b.ACP_BACKEND_ANTIGRAVITY: _direct_block,
        b.ACP_BACKEND_MISTRAL_VIBE: _direct_block,
    }
    backend = backend_of_provider_label(provider_type)
    build = builders.get(backend) if backend is not None else None
    block = build() if build is not None else ""
    if block and windows_write_limit(backend):
        block = block.removesuffix(_CLOSING) + _WRITE_LIMIT_LINE + _CLOSING
    return block


#: The loader IDs the KAS block spells out, as ``<server>::<tool>``. A small model that
#: knows a deferred tool by its bare name alone looks for a command of that name in the
#: shell.
_LOADER_IDS: tuple[str, ...] = ("kirocrew-core::browser",)
#: The ones an agent's block adds, for a tool its own prompt sends it to and its job-tool
#: row leaves behind the loader: a Bot's chat hands work to a worker with this one.
_AGENT_LOADER_IDS: dict[str, tuple[str, ...]] = {
    "kirocrew-mate-conductor": ("kirocrew-dashboard::session_create",),
}


def _kas_loader_line(agent: str | None) -> str:
    """How to load a deferred tool on KAS.

    It quotes the engine's two answers for a call to a deferred tool and its loader's two
    spellings, and says the loader's own "not available" is not the direct-call fallback
    above it, which keys on a refusal of the same words.
    """
    ids = (*_LOADER_IDS, *_AGENT_LOADER_IDS.get(agent or "", ()))
    spelled = ", ".join(f"`{i.partition('::')[2]}` is `tool::{i}`" for i in ids)
    return (
        "- `This tool is deferred` or `has not been loaded yet` means load the tool first. "
        "The loader is `load_resource` or `tool_load` by engine build: use the one your tool "
        "list has; if that loader itself is not available, use the other (not the "
        f"direct-call fallback above). Pass it the catalogue's exact ID ({spelled}), then "
        "call `tool_call` with that same ID.\n"
    )


def _kas_block(agent: str | None) -> str:
    recall_direct = _keeps_recall_direct(agent)
    examples = _examples_for(agent)
    return (
        "[TOOL NAMES]\n"
        "Kiro Crew's instructions, skills and memory use bare MCP operation names as "
        "lookup hints. Loading a tool, invoking it directly and passing an ID to an "
        "executor are different operations. Built-in tools keep their own names.\n"
        "Direct MCP calls:\n"
        "- For a directly exposed tool, call the exact name in its active tool definition. "
        "If a legacy loader asks for direct invocation but returns only a bare `tool_name` "
        "and no executor, use the qualified direct-call name, not the bare name. "
        "The direct-call spelling is `mcp_<server>_<tool>`, lower-case, with each `-` in "
        "the server name written as `_`; `@<server>/<tool>` is also a direct-call alias. "
        "An exact active definition takes precedence over this recipe. "
        f"Direct-call examples: {_examples(examples)}.\n"
        '- If a direct call using a bare name returns `Tool "<name>" is not available.`, '
        "retry with the qualified direct-call name. This fallback applies only to direct "
        "calls, never to loader inputs or executor IDs.\n"
        "Deferred tools and executors:\n"
        + ("" if recall_direct else _RECALL_LOAD_LINE)
        + _kas_loader_line(agent)
        + "- Before loading, copy the exact ID from the current catalogue; do not construct "
        "it from the direct-call examples above. Follow the available loader's instructions "
        "and wait for the schema result before calling.\n"
        "- If the result specifies an executor, use that executor, not a direct MCP call; "
        "if it names `tool_call` as the executor, pass its `tool_id` unchanged. Do not "
        "construct or rewrite that ID from a server name, tool name or display name. "
        "Do not reload a tool whose schema-load result is still in context.\n"
        "- If a loader or executor reports a tool unavailable, check the current catalogue "
        "and the loader's recovery guidance. It may be missing or outside this session's "
        "scope; do not assume a name rewrite will fix it or bypass restrictions.\n"
        "[End of tool names]\n\n"
    )
