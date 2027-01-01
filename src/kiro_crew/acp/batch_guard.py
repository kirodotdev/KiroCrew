"""The batch write guard: refuse a write-class tool call that quotes a value
only a call of its own parallel tool batch could have produced.

A model that sends a read and a write in ONE batch has not seen the read's
answer when it writes the write's arguments: the calls run in parallel, so a sha,
an id or a status the write quotes is a guess. This guard refuses the write and
tells the model to send it again once the read has returned. It judges the SET
of calls, not one command, which is why it is not a ``GATE_TIERS`` row or a
denied-command rule: the gate judges one call with no session state.

A write batched with a read is refused only when its argument text carries a
token (:func:`tokens_of`: a sha, an item, session or artifact id, a PR or run
number) the session has not seen (:class:`SeenTokens`). A write whose tokens
were all seen before does not depend on the read and passes. A call that mints
ids (:func:`is_creator`) counts as a producer like a read, so a ``bind`` quoting
the item id its batch's ``create`` returns is refused too, and so is a send to
the session key its batch's ``session_create`` returns.

Four parts:

* :func:`classify` -- read, write, or neither, from explicit tables. A tool the
  tables do not name is neither: it is never judged, and as a peer it counts
  only as proof, when its returned result printed the value a write quotes.
* :class:`SeenTokens` -- the tokens the session has seen, fed from prompts,
  every call's arguments, every result and the model's text.
* :class:`BatchWindow` -- which calls form one batch, fed by the transport from
  the ``tool_call`` frames and their terminal ``tool_call_update``. A call that
  arrives while no call is open starts a new batch; one that arrives while any
  call is open joins it; a member stays a member after it settles, until the
  next batch starts. A write the window never saw is not judged, and neither is
  a write whose read peers are announced only after its own approval.
* :func:`screen_approval` -- called by both transports' ``approve_tool`` after
  the security floor. When it refuses, it has already steered the reason into
  the running turn (the request is still unanswered, so the steer is queued and
  not dropped); the transport then rejects through its floor-refusal branch.

One more rule rides the same window, on KAS only (``_backend_of(...) == ACP_BACKEND_KAS``):
a shell command is refused while a file write announced before it in the same
batch (:func:`is_file_edit`) has not finished and the command names that file
(its path, or a word ending in its basename; any command when the write names
no path). KAS starts a batch's calls in no
fixed order, so the command could run before the file exists; it also asks one
permission at a time, so the command cannot be held until the write lands
(that would hold back the write's own request). The model runs the command
again in its next step (``DENY_CAUSE_BATCH_WRITE_RUN``).

A call the agent spec auto-approves never reaches ``approve_tool``, so on KAS
:func:`withhold_write_auto_approval` keeps each write-class MCP tool out of the
projected auto-approval while the guard is on; the gate answers it instead
(``batch-guard-grant``), and only a write batched with a read is refused.

On by default: ``hooks.batch_write_guard`` in config.json, ``false`` turns it
off (see :func:`guard_settings`). ``hooks.batch_write_guard_commands`` (empty by default)
lists extra write-command prefixes for tools only a local install knows; the
call being approved AND its shell peers are classified with them. It is a
discipline guard, not a security control: the security floor runs first and is
unchanged.
"""

from __future__ import annotations

import asyncio
import bisect
import functools
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from kiro_crew import verdict_log
from kiro_crew.acp._dispatch_parts.tool_call_provenance import (
    MAX_ACTIVE_TOOL_CALLS,
    TOOL_CALL_CACHE_MAX_PATH_CHARS,
    liveness_key,
)
from kiro_crew.acp.batch_guard_tokens import (
    MAX_SCANNED_TEXT_CHARS,
    is_hex,
    is_minted,
    json_pr_numbers,
    times_of,
    token_keys,
    tokens_of,
)
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.constants import DENY_CAUSE_BATCH_READ_WRITE, DENY_CAUSE_BATCH_WRITE_RUN
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.platform.tool_names import KIRO_CLI_NAME_BY_KAS_TOOL, KIRO_TOOL_ALIASES
from kiro_crew.program_name import windows_program_name
from kiro_crew.security import argv_rules as _argv_rules
from kiro_crew.security import shell_commands as _shell_commands
from kiro_crew.security import shell_normalizer as _shell
from kiro_crew.session_directive import deferred_tool_ids

logger = logging.getLogger(__name__)

__all__ = [
    "DENY_CAUSE_BATCH_READ_WRITE",
    "MAX_CLASSIFIED_COMMAND_CHARS",
    "READ",
    "WRITE",
    "BatchWindow",
    "SeenTokens",
    "classify",
    "classify_command",
    "guard_settings",
    "is_creator",
    "mark_resumed",
    "note_prompt",
    "note_text",
    "refusal_outcome",
    "screen_approval",
    "take_client_refusal",
    "withhold_write_auto_approval",
]

READ = "read"
WRITE = "write"

#: Characters of a shell command :func:`classify_command` reads, and the most a
#: window member keeps of one.
MAX_CLASSIFIED_COMMAND_CHARS = 8192

#: Seconds a batch member with no terminal update keeps its batch open
#: (see :class:`BatchWindow`). Longer than an ordinary tool call, so a slow read
#: still counts; short enough that a lost terminal does not hold the turn's
#: later writes in a stale batch.
OPEN_MEMBER_TTL_SECS = 600.0

#: SEL row for a batch-guard refusal: its own source, outcome and mechanism, so it
#: is never read as a security-floor refusal (``permission_floor.audit_refusal``).
AUDIT_SOURCE = "batch_guard"
OUTCOME_REJECTED_BATCH_GUARD = "rejected_batch_guard"
AUDIT_MECHANISM = "batch_write_guard"
#: The refusal for a batched write the guard failed to judge (fail closed).
UNJUDGED_REFUSAL = (
    "Blocked by the batch guard: this write-class call could not be checked against "
    "the other calls in its parallel tool batch. Nothing ran. Send this call again "
    "on its own in your next step."
)

# ── Tables ──

#: Built-ins by the kiro-cli name (KAS ids and kiro-cli's short stamps are mapped
#: onto these first, through ``platform.tool_names``).
_WRITE_BUILTINS: frozenset[str] = frozenset({"fs_write", "fs_append", "str_replace", "delete_file"})
_READ_BUILTINS: frozenset[str] = frozenset(
    {
        "fs_read",
        "list_directory",
        "read_file",
        "grep",
        "grep_search",
        "glob",
        "file_search",
        "web_fetch",
        "web_search",
        "remote_web_search",
    }
)
_SHELL_BUILTINS: frozenset[str] = frozenset({"execute_bash", "execute_pwsh", "run_command"})
#: The built-in writes that create or change a file a later command may run.
_FILE_EDIT_BUILTINS: frozenset[str] = frozenset({"fs_write", "fs_append", "str_replace"})

#: Kiro Crew's own MCP tools, keyed by ``(server, tool)``.
_WRITE_MCP_TOOLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("kirocrew-work", "work_report"),
        ("kirocrew-work", "work_ledger_record"),
        ("kirocrew-work", "work_ask_record"),
        ("kirocrew-work", "work_ledger_rebuild"),
        ("kirocrew-dashboard", "session_send"),
        ("kirocrew-dashboard", "session_broadcast"),
        ("kirocrew-core", "send_message"),
        ("kirocrew-core", "session_ledger_record"),
    }
)
#: Session tools whose result is the key of a session they just created. They
#: stay unclassified (:func:`classify` judges none of them), but as a peer each
#: is a creator: a write of the same batch naming a session key nobody has seen
#: can only have guessed the one being created.
_SESSION_CREATOR_MCP_TOOLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("kirocrew-dashboard", "session_create"),
        ("kirocrew-dashboard", "session_fork"),
        ("kirocrew-dashboard", "work_dispatch"),
    }
)
_READ_MCP_TOOLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("kirocrew-work", "work_brief"),
        ("kirocrew-work", "work_ledger_read"),
        ("kirocrew-work", "accept_eval"),
        ("kirocrew-dashboard", "session_status"),
        ("kirocrew-dashboard", "session_read_message"),
        ("kirocrew-dashboard", "worker_capabilities"),
        ("kirocrew-dashboard", "chat_folder_tree"),
        ("kirocrew-core", "memory_recall"),
        ("kirocrew-core", "search_chat_history"),
        ("kirocrew-core", "get_chat_session"),
        ("kirocrew-core", "skill_search"),
        ("kirocrew-core", "list_sessions"),
        ("kirocrew-core", "session_ledger_read"),
        ("kirocrew-core", "spawn_status"),
        ("kirocrew-core", "spawn_list"),
        ("kirocrew-core", "resource_status"),
        ("kirocrew-core", "artifact_get"),
        ("kirocrew-core", "artifact_list"),
        ("kirocrew-core", "local_knowledge_search"),
        ("kirocrew-core", "workflow_status"),
        ("kirocrew-core", "workflow_result"),
        ("kirocrew-core", "monitor_inspect"),
    }
)

#: ACP ``kind`` fallback, read only when the frame carried no tool identity.
_READ_KINDS: frozenset[str] = frozenset({"read", "fetch", "search"})
_WRITE_KINDS: frozenset[str] = frozenset({"edit", "delete", "move"})

#: ``gh`` subcommands that write, by group. Matched on the program's own words,
#: never on argument text, so ``git log --grep='gh pr merge'`` stays a read.
_GH_WRITE_VERBS: dict[str, frozenset[str]] = {
    "pr": frozenset({"merge", "create", "review", "comment", "close", "edit", "ready", "reopen"}),
    "issue": frozenset({"create", "comment", "close", "edit", "reopen"}),
    "release": frozenset({"create", "edit", "delete", "upload"}),
}
#: ``gh`` options that take a value, skipped when finding the subcommand.
_GH_VALUED_OPTIONS: frozenset[str] = frozenset(
    {
        "-R",
        "--repo",
        # gh api options that take a value, so the endpoint is found after them.
        "-H",
        "--header",
        "--hostname",
        "-q",
        "--jq",
        "-t",
        "--template",
        "-p",
        "--preview",
        "--cache",
        "-X",
        "--method",
        "-f",
        "-F",
        "--field",
        "--raw-field",
        "--input",
    }
)
_GH_API_METHOD_OPTIONS: frozenset[str] = frozenset({"-X", "--method"})
#: ``gh api`` options that add a request parameter (gh then defaults to POST).
_GH_API_FIELD_OPTIONS: frozenset[str] = frozenset({"-f", "-F", "--field", "--raw-field"})
_MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
#: ``git`` subcommands that write, and the git options that take a value.
_GIT_WRITE_SUBCOMMANDS: frozenset[str] = frozenset({"push", "commit"})
_GIT_VALUED_OPTIONS: frozenset[str] = frozenset({"-C", "-c", "--git-dir", "--work-tree"})

#: ``aws <service> <op>`` operations that only read.
_AWS_READ_OP_PREFIXES: tuple[str, ...] = (
    "describe",
    "get",
    "list",
    "head",
    "query",
    "scan",
    "search",
    "lookup",
    "filter",
    "batch-get",
    "wait",
    "ls",
    "help",
    "validate",
    "tail",
    "presign",
)
#: aws global options that take a value, skipped when finding service and op.
_AWS_VALUED_OPTIONS: frozenset[str] = frozenset(
    {
        "--profile",
        "--region",
        "--output",
        "--endpoint-url",
        "--query",
        "--color",
        "--ca-bundle",
        "--cli-read-timeout",
        "--cli-connect-timeout",
    }
)


def _positionals(words: list[str], valued: frozenset[str]) -> list[str]:
    """The non-option words after the program, skipping the value of each option
    in *valued* (``-C dir``; ``--opt=value`` carries its own). A bare ``-`` (stdin
    or stdout) is an operand, not an option."""
    positional: list[str] = []
    skip = False
    for word in words[1:]:
        if skip:
            skip = False
            continue
        if word.startswith("-") and word != "-":
            skip = word in valued
            continue
        positional.append(word)
    return positional


def _graphql_may_mutate(query: str) -> bool:
    """Whether a ``query`` field may hold a mutation. A body read from a file
    (``@path``) cannot be seen, so it counts as one; '#' comments before the
    operation are skipped."""
    if query.startswith("@"):
        return True
    text = query
    while True:
        text = text.lstrip()
        if not text.startswith("#"):
            return text.startswith("mutation")
        text = text.partition("\n")[2]


def _gh_is_write(words: list[str]) -> bool:
    positional = _positionals(words, _GH_VALUED_OPTIONS)
    if len(positional) >= 2 and positional[1] in _GH_WRITE_VERBS.get(positional[0], frozenset()):
        return True
    if positional[:1] != ["api"]:
        return False
    method = ""
    fields: list[str] = []
    has_input = False
    for i, word in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        flag, eq, inline = word.partition("=")
        if flag in _GH_API_METHOD_OPTIONS:
            method = inline if eq else nxt
        elif word.startswith("-X") and len(word) > 2:
            method = word[2:]
        elif flag in _GH_API_FIELD_OPTIONS:
            fields.append(inline if eq else nxt)
        elif word[:2] in ("-f", "-F") and len(word) > 2:
            # An attached operand (-fbody=done) is the same field as -f body=done.
            fields.append(word[2:])
        elif flag == "--input":
            has_input = True
    if "graphql" in positional[1:2]:
        # GraphQL always POSTs, whatever -X says; only a mutation writes.
        return (
            any(
                f.partition("=")[0] == "query" and _graphql_may_mutate(f.partition("=")[2])
                for f in fields
            )
            or has_input
        )
    if method:
        return method.upper() in _MUTATING_METHODS
    # With parameters and no explicit method, gh api sends POST.
    return bool(fields) or has_input


def _git_is_write(words: list[str]) -> bool:
    positional = _positionals(words, _GIT_VALUED_OPTIONS)
    return bool(positional) and positional[0] in _GIT_WRITE_SUBCOMMANDS


#: Programs that only show what reaches their stdin; with no redirection on the
#: line, an ``aws s3 cp <src> -`` piped into them writes no file.
_STDOUT_VIEWERS: frozenset[str] = frozenset(
    {"head", "tail", "cat", "less", "more", "grep", "jq", "wc", "sort", "uniq", "cut"}
)


def _aws_is_write(words: list[str], stdout_to_file: bool = False) -> bool:
    positional = _positionals(words, _AWS_VALUED_OPTIONS)
    if len(positional) < 2:
        return False
    # ``aws s3 cp <src> -`` copies to stdout: a read. Only that exact shape, so a
    # local file target, stdout redirected into a file, or an upload from stdin
    # (``cp - s3://...``) stays a write, as every ``s3 cp`` was before.
    if positional[:2] == ["s3", "cp"] and len(positional) == 4 and positional[3] == "-":
        # *stdout_to_file*: the line may put the copy into a file (see classify_command).
        return positional[2] == "-" or stdout_to_file
    return not positional[1].lower().startswith(_AWS_READ_OP_PREFIXES)


def _prefix_words(extra_write_commands: tuple[str, ...]) -> list[list[str]]:
    prefixes = []
    for prefix in extra_write_commands:
        words = _shell._shell_tokens(prefix.strip()) if isinstance(prefix, str) else []
        if words:
            # Compared with a command's program words, so reduced the same way.
            prefixes.append([windows_program_name(_shell._program_basename(words[0])), *words[1:]])
    return prefixes


#: ``aws <service> <op>`` operations whose result carries a new id.
_AWS_CREATOR_OP_PREFIXES: tuple[str, ...] = ("start-", "create-")


def _program_commands(command: str) -> list[list[str]]:
    """Each command *command* runs, as its program's basename and its arguments.

    Read by the shared reader (:func:`security.shell_commands.read_commands`) and
    stepped past wrappers and ``NAME=value`` the way the deny rules are
    (:func:`security.argv_rules._program_args`), so the guard and the floor split
    a command line the same way. That reader stops at a live ``<<``: a here-document
    and everything after it is not judged here, so a write placed there passes.
    """
    return [words for words, _stdout_to_file in _program_commands_and_redirects(command)]


def _program_commands_and_redirects(command: str) -> list[tuple[list[str], bool]]:
    """:func:`_program_commands`, each with whether it sends its stdout to a file
    (a ``>``, ``>>``, ``1>`` or ``&>`` redirection; ``2>`` and ``<`` do not count)."""
    text = _shell._fold_line_continuations(command) if "\\\n" in command else command
    out: list[tuple[list[str], bool]] = []
    for cmd in _shell_commands.read_commands(text):
        if not cmd.argv:
            continue
        tokens = _shell._shell_tokens(" ".join(text[w.start : w.end] for w in cmd.argv))
        program = _argv_rules._program_args(tokens)
        if program is not None:
            ops = [text[w.start : w.end] for w, _target in cmd.redirects]
            to_file = any(">" in op and not op.startswith("2") for op in ops)
            out.append(([windows_program_name(program[0]), *program[1]], to_file))
    return out


def classify_command(command: str, extra_write_commands: tuple[str, ...] = ()) -> str:
    """READ, WRITE, or ``""`` (no command to judge) for a shell command line.

    A command (as :func:`_program_commands` reads it) is a write when its
    program and subcommand words are a write in the tables, or when its words start
    with one of *extra_write_commands*, the operator's own prefixes
    (``hooks.batch_write_guard_commands``). Argument text is never matched.
    """
    # Bounded first: this runs on the event loop for every tool_call frame, and a
    # backend-authored command can be megabytes long. A write named only past the
    # head reads as a read: the guard misses it, it never refuses more.
    command = command[:MAX_CLASSIFIED_COMMAND_CHARS]
    if not command.strip():
        return ""
    prefixes = _prefix_words(extra_write_commands)
    commands = _program_commands_and_redirects(command)
    # An ``aws s3 cp <src> -`` is a read only when nothing on the line can put what
    # it prints into a file: no command redirects its stdout to one, and every other
    # command is a viewer. ``| gzip > f`` or ``| tee f`` keeps it a write.
    line_to_file = any(to_file for _words, to_file in commands) or any(
        words[0] != "aws" and words[0] not in _STDOUT_VIEWERS for words, _to_file in commands
    )
    for words, _to_file in commands:
        if any(words[: len(p)] == p for p in prefixes):
            return WRITE
        program = words[0]
        if program == "gh" and _gh_is_write(words):
            return WRITE
        if program == "git" and _git_is_write(words):
            return WRITE
        if program == "aws" and _aws_is_write(words, line_to_file):
            return WRITE
    return READ


def _tool_identity(event: Any) -> tuple[str, str]:
    """``(server, tool)`` from the harness-stamped identity, never the title."""
    server = str(getattr(event, "mcp_server_name", "") or "").lstrip("@")
    name = str(getattr(event, "harness_builtin_tool", "") or getattr(event, "tool_name", "") or "")
    name = name.lstrip("@")
    if "/" in name:
        prefix, name = name.rsplit("/", 1)
        server = server or prefix
    return server, name


def _command_of(event: Any) -> str:
    try:
        command = event.shell_command
    except Exception:
        command = None
    return command if isinstance(command, str) else ""


def _is_shell_call(event: Any) -> bool:
    server, name = _tool_identity(event)
    if server:
        return False
    if name:
        return KIRO_TOOL_ALIASES.get(name, name) in _SHELL_BUILTINS
    return bool(getattr(event, "is_shell", False))


def classify(event: Any, extra_write_commands: tuple[str, ...] = ()) -> str:
    """READ, WRITE, or ``""`` (not guarded) for one tool-call event.

    *extra_write_commands* reaches :func:`classify_command` for a shell call.
    """
    if _is_shell_call(event):
        return classify_command(_command_of(event), extra_write_commands)
    server, name = _tool_identity(event)
    if server:
        if (server, name) in _WRITE_MCP_TOOLS:
            return WRITE
        if (server, name) in _READ_MCP_TOOLS:
            return READ
        return ""
    if name:
        builtin = KIRO_TOOL_ALIASES.get(name, name)
        if builtin in _WRITE_BUILTINS:
            return WRITE
        if builtin in _READ_BUILTINS:
            return READ
        policy_name = KIRO_CLI_NAME_BY_KAS_TOOL.get(builtin, "")
        if policy_name in _READ_BUILTINS:
            return READ
        if policy_name in _WRITE_BUILTINS:
            return WRITE
        return ""
    kind = str(getattr(event, "tool_kind", "") or "")
    if kind in _READ_KINDS:
        return READ
    if kind in _WRITE_KINDS:
        return WRITE
    return ""


def is_file_edit(event: Any) -> bool:
    """Whether *event* is a built-in file write (``fs_write``, ``fs_append``,
    ``str_replace``, by kiro-cli or KAS name), or names no tool and has the ACP
    kind ``edit``."""
    server, name = _tool_identity(event)
    if server:
        return False
    if name:
        builtin = KIRO_TOOL_ALIASES.get(name, name)
        return (
            builtin in _FILE_EDIT_BUILTINS
            or KIRO_CLI_NAME_BY_KAS_TOOL.get(builtin, "") in _FILE_EDIT_BUILTINS
        )
    return str(getattr(event, "tool_kind", "") or "") == "edit"


def _edit_paths(event: Any) -> frozenset[str]:
    """The target of a file write *event*, as each full path and its basename,
    from its arguments' ``path`` (or ``file_path``) and the edit's diff path.

    A path over :data:`TOOL_CALL_CACHE_MAX_PATH_CHARS` makes the target unknown
    (empty), never a cut path: the member stays bounded, and an unknown target
    refuses any command batched after the write."""
    raw = getattr(event, "raw_tool_params", None)
    found = [raw.get(k) for k in ("path", "file_path")] if isinstance(raw, dict) else []
    found.append(getattr(event, "diff_path", ""))
    out: set[str] = set()
    for path in found:
        if isinstance(path, str) and path.strip():
            if len(path) > TOOL_CALL_CACHE_MAX_PATH_CHARS:
                return frozenset()
            out.add(path)
            out.add(_basename(path))
    out.discard("")
    return frozenset(out)


def _basename(word: str) -> str:
    return word.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1]


#: Shell operators a word may be glued to (``hello.py>out.txt``), split off
#: before the words of a command are compared with a write's path.
_SHELL_GLUE = str.maketrans({c: " " for c in ";|&<>()`'\"="})


def _command_names(command: str) -> frozenset[str]:
    """Each word of *command* and its basename, for matching a write's path.

    shortcut: a command reaching the file only through a name it builds (``import
    hello``, a glob, ``$VAR``) is not matched and runs as on main; widen this if
    such a race is seen.
    """
    out: set[str] = set()
    for word in command[:MAX_CLASSIFIED_COMMAND_CHARS].translate(_SHELL_GLUE).split():
        out.add(word)
        out.add(_basename(word))
    out.discard("")
    return frozenset(out)


def is_creator(event: Any, extra_write_commands: tuple[str, ...] = ()) -> bool:
    """Whether the RESULT of *event* carries new ids that a later call may quote:
    a ledger ``create``, a ``gh pr``/``issue create``, a ``git commit`` or
    ``push``, an ``aws`` ``start-``/``create-`` operation, or a session tool that
    returns a new session key (:data:`_SESSION_CREATOR_MCP_TOOLS`). Among the
    other calls only write-class ones can be creators."""
    if _tool_identity(event) in _SESSION_CREATOR_MCP_TOOLS:
        return True
    if classify(event, extra_write_commands) != WRITE:
        return False
    if _is_shell_call(event):
        return _shell_creates(_command_of(event))
    if _tool_identity(event) == ("kirocrew-work", "work_ledger_record"):
        args = _mcp_arguments(event, "kirocrew-work", "work_ledger_record")
        return args.get("action") == "create"
    return False


def _mcp_arguments(event: Any, server: str, tool: str) -> dict[str, Any]:
    """The arguments of an MCP call to *server*/*tool*, read through the
    envelopes harnesses wrap them in (``{server, tool, arguments}``,
    ``{tool_id, arguments}``) when the envelope names that same tool."""
    raw = getattr(event, "raw_tool_params", None)
    if not isinstance(raw, dict):
        try:
            raw = json.loads(str(getattr(event, "tool_input", "") or "") or "{}")
        except (ValueError, RecursionError):
            return {}
    if not isinstance(raw, dict):
        return {}
    inner = raw.get("arguments")
    keys = set(raw) - {"_meta"}
    if isinstance(inner, dict):
        if keys == {"server", "tool", "arguments"}:
            if raw.get("tool") == tool and raw.get("server") in (server, f"@{server}"):
                return inner
        elif keys == {"tool_id", "arguments"}:
            if raw.get("tool_id") in deferred_tool_ids(server, tool):
                return inner
    return raw


def _shell_creates(command: str) -> bool:
    for words in _program_commands(command[:MAX_CLASSIFIED_COMMAND_CHARS]):
        program = words[0]
        if program == "gh":
            positional = _positionals(words, _GH_VALUED_OPTIONS)
            if positional[:2] in (["pr", "create"], ["issue", "create"]):
                return True
        elif program == "git" and _git_is_write(words):
            return True
        elif program == "aws":
            positional = _positionals(words, _AWS_VALUED_OPTIONS)
            if len(positional) >= 2 and positional[1].lower().startswith(_AWS_CREATOR_OP_PREFIXES):
                return True
    return False


# -- Tokens --

#: Tokens (with their sha prefixes) one session keeps. At the bound the oldest are
#: dropped and the set stops being complete (see :class:`SeenTokens`).
MAX_SEEN_TOKENS = 65536

#: Tokens one batch member's result, or the model's text since the batch began,
#: keeps before the batch ends. Past it the rest is dropped and the seen set is
#: marked incomplete, so a dropped value can never cause a refusal.
MAX_BATCH_TOKENS = 8192

#: Characters of the model's previous text chunk kept so a token split across
#: two streamed chunks is still read whole.
_CHUNK_TAIL_CHARS = 64

_keys = token_keys


def _all_tokens(text: Any) -> frozenset[str]:
    """The tokens and the to-the-second times in *text*."""
    return frozenset(tokens_of(text) | times_of(text))


def _resume_at(text: str, end: int, stop: int) -> tuple[int, int]:
    """Where to read *text* (up to *stop*) again once it was read up to *end*: the
    :data:`_CHUNK_TAIL_CHARS` before it, so a token split at *end* is read whole,
    and the two characters before those, so a separator's context (``-``, ``#``,
    an escape such as ``\\n``) is kept; times are read from there, as one can be
    glued to a word (``..._at_12:34:56``). Tokens are read from past a word cut
    there at its front, so its tail is not read as a token of its own: when it
    runs past *end*, it is longer than any token on every read."""
    back = end - _CHUNK_TAIL_CHARS - 2
    if back <= 0:
        return 0, 0
    start = back
    while start < stop and (text[start].isalnum() or text[start] == "_"):
        start += 1
    return back, start


def _is_time(token: str) -> bool:
    return len(token) == 8 and token[2] == ":" and token[5] == ":"


def _keys_of(member: Any) -> set[str]:
    """The lookup keys of what *member* printed beyond its own arguments."""
    return {k for t in member.output for k in _keys(t)} - {
        k for t in member.tokens for k in _keys(t)
    }


def _known(token: str, keys: Any) -> bool:
    """Whether a QUOTED *token* is in *keys* (built with :func:`_keys` from what
    was seen). One way: the token itself, never its own prefixes."""
    return token in keys


class SeenTokens:
    """The tokens one session has seen: in a prompt, a call's arguments, a result
    or the model's own text. Insertion-ordered and bounded by
    :data:`MAX_SEEN_TOKENS`.

    ``complete`` is False when the set may lack what the model saw: the session
    was resumed (its history predates this transport) or the bound dropped
    tokens. A refusal then needs proof (see :meth:`BatchWindow.refusal_for`), so
    an incomplete set can only make the guard refuse less.
    """

    def __init__(self) -> None:
        # Ordered so the oldest key is evicted in constant time.
        self._keys: OrderedDict[str, None] = OrderedDict()
        #: The session was loaded with history this transport did not see.
        self.resumed = False
        #: The bound dropped tokens.
        self.dropped = False

    @property
    def complete(self) -> bool:
        return not (self.resumed or self.dropped)

    @complete.setter
    def complete(self, value: bool) -> None:
        # Marking the set incomplete outside a resume means tokens were dropped.
        if not value:
            self.dropped = True

    def __len__(self) -> int:
        return len(self._keys)

    def __contains__(self, token: object) -> bool:
        return isinstance(token, str) and _known(token, self._keys)

    def add(self, tokens: Any) -> None:
        keys = self._keys
        for token in tokens:
            for key in _keys(token):
                if key in keys:
                    keys.move_to_end(key)
                    continue
                keys[key] = None
                if len(keys) > MAX_SEEN_TOKENS:
                    keys.popitem(last=False)
                    self.dropped = True


# ── Window ──


@dataclass
class _Member:
    """One call of the batch: its class, for a shell call its bounded command (so
    it can be classified again with the operator's prefixes), the tokens of its
    arguments, whether it mints ids, and the tokens of its result, with how much
    of the result's cumulative text was read: its length, its last characters and
    the hash of what precedes them."""

    klass: str
    command: str = ""
    tokens: frozenset[str] = frozenset()
    creator: bool = False
    output: frozenset[str] = frozenset()
    #: A file write (:func:`is_file_edit`), for the write-then-run rule.
    edit: bool = False
    #: The write's target, as full paths and basenames (:func:`_edit_paths`);
    #: empty when the frames named none.
    paths: frozenset[str] = frozenset()
    scanned: int = 0
    scanned_tail: str = ""
    scanned_hash: int = 0
    #: Runtime Fabric only: what the member was last read from, and the class that
    #: reading gave (``batch_guard_fabric``).
    reading: tuple[tuple[Any, ...], str] | None = field(default=None, compare=False, repr=False)

    def class_with(self, extra_write_commands: tuple[str, ...]) -> str:
        if self.command and extra_write_commands:
            return classify_command(self.command, extra_write_commands)
        return self.klass


class BatchWindow:
    """The calls of the current parallel batch on one session.

    Keyed by :func:`liveness_key`, the bounded key the transports' in-flight
    bookkeeping holds, and bounded by the same :data:`MAX_ACTIVE_TOOL_CALLS`, so a
    backend that never sends terminal updates or sends huge ids cannot grow it.
    Calls past the bound are not admitted and so not judged; the first overflow of
    each batch is logged.

    A member counts as open from its ``tool_call`` until its terminal update, a
    refusal by this guard, or :data:`OPEN_MEMBER_TTL_SECS`, whichever comes first.
    The bound is for a terminal the backend never sends: without it the batch
    would stay open for the rest of the turn and every resent write would join it.
    Expiry only ever ends a batch early, so it can miss a refusal but never adds one.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic, *, gated: bool = False) -> None:
        #: A transport's window collects tokens only while ``hooks.batch_write_guard``
        #: is on, as :func:`refresh_feeding` last read it off the event loop; a
        #: bare window (tests, tools) always does.
        self._gated = gated
        self._feeding: bool | None = None
        self._members: dict[str, _Member] = {}
        #: Open members by key, with the time each was dispatched.
        self._open: dict[str, float] = {}
        self._overflowed = False
        self._clock = clock
        #: What the session has seen. Unlike the members it outlives a turn.
        self.seen = SeenTokens()
        #: Tokens of the model's text that belongs to the current batch (written
        #: while composing it or while its calls run): they join :attr:`seen`
        #: with the batch's arguments and results when it ends, so a value the
        #: model writes while composing a batch is not counted by that batch.
        self._pending: set[str] = set()
        #: Tokens of text written while no call is open: the model composing its
        #: next batch. They become that batch's :attr:`_pending` when it starts.
        self._next: set[str] = set()
        #: The end of the last text chunk, read again with the next one.
        self._tail = ""
        #: Tokens a refusal of this batch named: not learned when it ends.
        self._guessed: set[str] = set()
        #: Every token a refusal named, until a result prints it. A prompt that
        #: echoes it (a refusal-recovery prompt quotes the refused call) does not
        #: make it seen. Bounded by :data:`MAX_BATCH_TOKENS`, oldest first.
        self._refused: OrderedDict[str, None] = OrderedDict()
        #: Keys of calls whose ``tool_call`` could not be recorded (an error while
        #: classifying it): a write among them is refused, not passed unjudged.
        #: Bounded like the members; cleared each prompt turn.
        self._unrecorded: set[str] = set()

    def _refused_filter(self) -> Callable[[str], bool]:
        """Whether a token names a refused guess: one a refusal named, or a cut
        of 7 or more characters of a refused sha (a shortened echo of any
        length). Matched against the full refused tokens, so a 13-39 character
        cut is caught too."""
        names = set(self._refused) | self._guessed
        if not names:
            return lambda token: False
        # Sorted once: the refused shas a token is a cut of start at its insertion
        # point, so each token costs one lookup, not one scan of the set.
        shas = sorted(name for name in names if is_hex(name))

        def refused(token: str) -> bool:
            if token in names:
                return True
            if not is_hex(token):
                return False
            i = bisect.bisect_left(shas, token)
            return i < len(shas) and shas[i].startswith(token)

        return refused

    def _tokens(self, text: Any) -> frozenset[str]:
        """The tokens of *text* (a call's arguments or a result), or none while
        this window does not collect them."""
        return self._scanned(text) if self._feeds() else frozenset()

    def _arg_tokens(self, text: Any, edit: bool, *, starts: bool = False) -> frozenset[str]:
        """The tokens of a call's argument *text* (:meth:`_tokens`). In a file
        write (*edit*) a ``#`` and digits is no PR or issue number (a colour,
        ``#333``): it is never cited, and is seen when its batch ends, as the
        model's text is (:meth:`note_text`; *starts*: the call opens a batch)."""
        tokens = self._tokens(text)
        if not edit or not tokens:
            return tokens
        kept = frozenset(tokens_of(text, hash_numbers=False) | times_of(text))
        self._join(self._next if starts else self._pending, tokens - kept)
        return kept

    def _join(self, bucket: set[str], tokens: Any) -> None:
        """Add *tokens* to the text bucket *bucket*, bounded (:meth:`_bounded`)."""
        bucket |= tokens
        if len(bucket) > MAX_BATCH_TOKENS:
            bounded = set(self._bounded(bucket))
            bucket.clear()
            bucket |= bounded

    def _scanned(self, text: Any) -> frozenset[str]:
        """The tokens of seen text (a prompt, model text, arguments or a result); text past
        :data:`MAX_SCANNED_TEXT_CHARS` is not read, so it marks :attr:`seen`
        incomplete, like :meth:`_bounded`."""
        if isinstance(text, str) and len(text) > MAX_SCANNED_TEXT_CHARS:
            self.seen.complete = False
        return _all_tokens(text)

    def _feeds(self) -> bool:
        """Whether tokens are collected now. A gated window collects only after
        :func:`refresh_feeding` found the guard on; until then, or while it is
        off, it keeps none and its seen set is marked incomplete, so a guard
        switched on later in the session refuses only on proof. Never reads the
        config itself, so it is safe on the event loop."""
        if not self._gated:
            return True
        if not self._feeding:
            self.seen.dropped = True
            return False
        return True

    def set_feeding(self, enabled: bool) -> None:
        """Record whether the guard is on (see :func:`refresh_feeding`)."""
        self._feeding = bool(enabled)
        if not self._feeding:
            self.seen.dropped = True

    def _expire_open(self) -> None:
        cutoff = self._clock() - OPEN_MEMBER_TTL_SECS
        for key in [k for k, ts in self._open.items() if ts <= cutoff]:
            del self._open[key]

    def __len__(self) -> int:
        return len(self._members)

    def _absorb(self) -> None:
        """The ending batch's arguments, results and model text become seen."""
        # A refused write never ran, so the value it guessed is not learned, unless
        # a result really printed it.
        printed = {t for member in self._members.values() for t in member.output}
        for token in printed:
            self._refused.pop(token, None)
        self._guessed -= printed
        refused = self._refused_filter()
        for member in self._members.values():
            self.seen.add(t for t in member.tokens if not refused(t))
            self.seen.add(member.output)
        self.seen.add(t for t in self._pending if not refused(t))
        self._pending = self._next
        self._next = set()
        self._guessed = set()

    def dispatched(
        self,
        call_id: str,
        klass: str,
        command: str = "",
        *,
        text: str = "",
        creator: bool = False,
        edit: bool = False,
        paths: frozenset[str] = frozenset(),
    ) -> None:
        """A ``tool_call`` frame announced *call_id* with class *klass* (and, for a
        shell call, *command*; *text* is its argument text, the command when not
        given; *creator* marks a call whose result mints ids; *edit* a file
        write, *paths* its target). A second frame for the same id updates it."""
        key = liveness_key(call_id)
        if not key:
            return
        if key not in self._members:
            # Before *starts* is read: a batch whose open members all expired ends here.
            self._expire_open()
        member = _Member(
            klass,
            command[:MAX_CLASSIFIED_COMMAND_CHARS],
            self._arg_tokens(
                text or command, edit, starts=not self._open and key not in self._members
            ),
            creator,
            edit=edit,
            paths=paths,
        )
        if key in self._members:
            # A later frame for a call already held (a refinement, a repeat)
            # refreshes what it is, never whether it is still open: a settled
            # read must not reopen the batch.
            self._members[key] = self._merged(self._members[key], member)
            return
        self._expire_open()
        if not self._open:
            self._absorb()
            self._members.clear()
            self._overflowed = False
        if len(self._members) >= MAX_ACTIVE_TOOL_CALLS:
            if not self._overflowed:
                self._overflowed = True
                logger.warning(
                    "batch guard: a batch passed %d calls; later calls are not judged",
                    MAX_ACTIVE_TOOL_CALLS,
                )
            return
        self._members[key] = member
        self._open[key] = self._clock()

    @staticmethod
    def _merged(held: _Member, new: _Member) -> _Member:
        """*new* in place of *held*, keeping what *new* does not carry: a later
        frame with no input keeps the arguments' tokens, and the result stays."""
        return _Member(
            new.klass,
            new.command or held.command,
            new.tokens or held.tokens,
            new.creator or held.creator,
            held.output,
            new.edit or held.edit,
            new.paths or held.paths,
            held.scanned,
            held.scanned_tail,
            held.scanned_hash,
        )

    def refresh(
        self,
        call_id: str,
        klass: str,
        command: str = "",
        *,
        text: str = "",
        creator: bool = False,
    ) -> None:
        """Update a held member with what a later event resolved (its permission
        request may name a tool its frame did not). A member the window does not
        hold, or an event that resolves neither a class nor a creator, changes
        nothing; a creator has no class, so it keeps the one the member holds.
        The member's open or settled state is never touched."""
        key = liveness_key(call_id)
        if (klass or creator) and key in self._members:
            new = _Member(
                klass or self._members[key].klass,
                command[:MAX_CLASSIFIED_COMMAND_CHARS],
                self._arg_tokens(text or command, self._members[key].edit),
                creator,
            )
            self._members[key] = self._merged(self._members[key], new)

    def forget(self, call_id: str) -> None:
        """*call_id* is a native sub-agent's call, named so only by a frame after
        its ``tool_call``: it leaves the batch, open or settled. Its arguments and
        result are the sub-agent's; what it found reaches the lead in the Agent
        call's own result. What it held until now is still seen when the batch
        ends, as it was while it was a member."""
        key = liveness_key(call_id)
        member = self._members.pop(key, None)
        self._open.pop(key, None)
        if member is not None:
            self._join(self._pending, member.tokens | member.output)

    def mark_unrecorded(self, call_id: str) -> None:
        """*call_id*'s ``tool_call`` could not be recorded; its write is refused."""
        key = liveness_key(call_id)
        if key and len(self._unrecorded) < MAX_ACTIVE_TOOL_CALLS:
            self._unrecorded.add(key)

    def settled(self, call_id: str, output: str = "") -> None:
        """*call_id* reached a terminal status, with *output* its result text. It
        stays a member of its batch."""
        self._open.pop(liveness_key(call_id), None)
        # The terminal text is read whole: a ``"pr"`` field nested in JSON is
        # found by parsing all of it, which a cut of it cannot do.
        self.printed(call_id, output, whole=True)

    def open_edit_before(self, call_id: str) -> bool:
        """Whether a file write announced before *call_id* in this batch is still
        open (not finished, or not even approved yet) and the command
        (*call_id*'s held command) may read it: a word of the command is the
        write's path, or ends in its basename. A write whose path the frames did
        not name counts for any command. Never raises."""
        key = liveness_key(call_id)
        command = self._members.get(key)
        if command is None:
            return False
        self._expire_open()
        names = _command_names(command.command)
        for held, member in self._members.items():
            if held == key:
                return False
            if member.edit and held in self._open:
                if not member.paths or member.paths & names:
                    return True
        return False

    def printed(self, call_id: str, output: str, *, whole: bool = False) -> None:
        """*call_id* returned *output*, in a terminal update or one before it; the
        call stays open until its terminal update. *output* is cumulative, so
        what it shares with the text already read is not read again: reading
        resumes where it stops matching that text, :data:`_CHUNK_TAIL_CHARS`
        before it. All of it is read when *whole*, or when what precedes the
        remembered tail differs (a delta, a rewritten result)."""
        member = self._members.get(liveness_key(call_id))
        if member is None or not output or not self._feeds():
            return
        if len(output) > MAX_SCANNED_TEXT_CHARS:
            self.seen.complete = False
        end = min(len(output), MAX_SCANNED_TEXT_CHARS)
        start = 0
        tail = member.scanned_tail
        base = member.scanned - len(tail)
        # The hash proves the text before the tail unchanged (keyed per process,
        # so a result cannot be made to collide). The tail is compared one
        # character at a time: a JSON-encoded result ends in its closing
        # brackets, which the next cumulative update moves past.
        if not whole and tail and hash(output[:base]) == member.scanned_hash:
            start = base
            for old, new in zip(tail, output[base:end]):
                if old != new:
                    break
                start += 1
        back, resume = _resume_at(output, start, end)
        if back:
            # A cut is never parsed as JSON (the ``,`` before it keeps
            # tokens_of from trying): the ``"pr"`` field parse needs all of the
            # text, so it reads the whole text on every update instead. The
            # ``:`` before the times' cut refuses a time at its first character,
            # whose left neighbour the cut lost.
            found = frozenset(
                tokens_of("," + output[resume:end])
                | times_of(":" + output[back:end])
                | json_pr_numbers(output)
            )
        else:
            found = self._scanned(output[:end])
        member.output = self._bounded(member.output | found)
        member.scanned = end
        member.scanned_tail = output[max(0, end - _CHUNK_TAIL_CHARS) : end]
        member.scanned_hash = hash(output[: end - len(member.scanned_tail)])

    def note_text(self, text: str) -> None:
        """The model wrote *text*: seen once the current batch ends."""
        if not self._feeds():
            return
        joined = self._tail + text
        self._tail = joined[-_CHUNK_TAIL_CHARS:]
        # Text written while no call is open composes the next batch.
        bucket = self._pending if self._open else self._next
        new = self._scanned(joined) - bucket
        if new:
            bucket |= new
            if len(bucket) > MAX_BATCH_TOKENS:
                bounded = set(self._bounded(bucket))
                bucket.clear()
                bucket |= bounded

    def _bounded(self, tokens: Any) -> frozenset[str]:
        """*tokens*, cut to :data:`MAX_BATCH_TOKENS`; a cut marks :attr:`seen`
        incomplete."""
        if len(tokens) <= MAX_BATCH_TOKENS:
            return frozenset(tokens)
        self.seen.complete = False
        return frozenset(sorted(tokens)[:MAX_BATCH_TOKENS])

    def note_prompt(self, text: str) -> None:
        """A prompt carried *text*: seen at once, except a token a refusal named
        that no result has printed since."""
        if not self._feeds():
            return
        refused = self._refused_filter()
        self.seen.add(t for t in self._scanned(text) if not refused(t))

    def mark_resumed(self) -> None:
        """The session's history predates this window: refuse only on proof, or on
        a minted id the resumed text never showed when a creator is in the batch."""
        self.seen.resumed = True

    def reset(self) -> None:
        """A new prompt turn: no batch carries over; what was seen does."""
        self._absorb()
        # The members are absorbed once; a second pass, with none left, learns
        # the text written after the last batch.
        self._members.clear()
        self._absorb()
        self._open.clear()
        self._overflowed = False
        self._unrecorded.clear()

    def refusal_for(
        self, call_id: str, klass: str, extra_write_commands: tuple[str, ...] = ()
    ) -> str | None:
        """The refusal for approving *call_id* (class *klass*), or ``None``.

        Refused when the call's arguments carry a token that neither the session
        nor the batch's own arguments had shown, and either another member is a
        read or a creator (with a complete :attr:`seen` set), or a returned peer
        that is not a plain write printed that token beyond its own arguments
        (proof). A to-the-second time refuses
        only on proof. Never raises: a write it cannot judge is refused.
        """
        if klass != WRITE:
            return None
        try:
            return self._refusal(liveness_key(call_id), extra_write_commands)
        except Exception:
            logger.warning("batch guard: could not judge a write; refusing it", exc_info=True)
            return UNJUDGED_REFUSAL

    def _refusal(self, key: str, extra_write_commands: tuple[str, ...]) -> str | None:
        member = self._members.get(key)
        if member is None:
            return None
        peers = [m for k, m in self._members.items() if k != key]
        if not peers:
            return None
        # A value the model passed INTO a non-write peer (the PR a read views) is
        # its own choice, not a guess; one another write carries is the same guess.
        written = {
            k
            for m in peers
            if m.class_with(extra_write_commands) != WRITE
            for t in m.tokens
            for k in _keys(t)
        }
        unseen = sorted(t for t in member.tokens if t not in self.seen and not _known(t, written))
        # Proof: a returned read, creator or unclassified peer printed the value.
        # A to-the-second time counts only this way, since a model stamps its
        # own reports.
        # Proof comes from what a peer printed beyond its own arguments, and never
        # from a plain write: a merge printing back the PR it was given is no
        # source for a comment on that PR.
        sources = [m for m in peers if m.creator or m.class_with(extra_write_commands) != WRITE]
        returned = {k for m in sources for k in _keys_of(m)}
        proven = [t for t in unseen if _known(t, returned)]
        producers = sum(1 for m in peers if m.creator or m.class_with(extra_write_commands) == READ)
        if self.seen.complete and producers:
            hits = proven + [t for t in unseen if t not in proven and not _is_time(t)]
        elif self.seen.resumed and not self.seen.dropped and any(m.creator for m in peers):
            # A resumed session: any value may come from history this window
            # lacks, a worker's key or an item id included. A minted id the
            # resumed text never showed is still a guess next to a creator,
            # which may be minting that very id.
            hits = proven + [t for t in unseen if t not in proven and is_minted(t)]
        else:
            hits = proven
        if not hits:
            return None
        # The peers able to return such values: producers, and any other peer
        # whose result printed a cited value.
        able = sum(
            1
            for m in peers
            if m.creator
            or m.class_with(extra_write_commands) == READ
            or (m in sources and any(_known(t, _keys_of(m)) for t in proven))
        )
        self._guessed.update(hits)
        if len(self._guessed) > MAX_BATCH_TOKENS:
            self._guessed = set(self._bounded(self._guessed))
        for token in hits:
            self._refused[token] = None
            self._refused.move_to_end(token)
        while len(self._refused) > MAX_BATCH_TOKENS:
            self._refused.popitem(last=False)
        return (
            "Blocked by the batch guard: this write-class call cites "
            + ", ".join(f"`{t[:12]}`" for t in hits[:3])
            + ", which no call had returned when it was sent, and it was issued in the same "
            f"parallel tool batch as {len(peers)} call(s), {able} of them able to "
            "return such values. Nothing ran. Wait for those calls to return, check their "
            "output, then send this call again on its own in your next step."
        )


def _input_text(event: Any) -> str:
    """The argument text of *event*: its raw arguments when the frame carried
    them, else its tool input, else its shell command. ``tool_input`` can be a
    rendered edit diff that includes text the arguments never quoted."""
    raw = getattr(event, "raw_tool_params", None)
    if isinstance(raw, dict) and raw:
        try:
            return json.dumps(raw, ensure_ascii=False, default=str)
        except (TypeError, ValueError, RecursionError):
            pass
    text = getattr(event, "tool_input", "")
    return text if isinstance(text, str) and text else _command_of(event)


def note_dispatched(window: BatchWindow | None, event: Any) -> None:
    """Feed a ``tool_call`` (or its refinement) into *window*. Never raises."""
    if window is None:
        return
    call_id = ""
    try:
        call_id = str(getattr(event, "tool_call_id", "") or "")
        if runtime_fabric_on():
            from kiro_crew.acp import batch_guard_fabric  # noqa: PLC0415 -- on only

            batch_guard_fabric.dispatched(window, call_id, event)
            return
        command = _command_of(event) if _is_shell_call(event) else ""
        window.dispatched(
            call_id,
            classify(event),
            command,
            text=_input_text(event),
            creator=is_creator(event),
            edit=is_file_edit(event),
            paths=_edit_paths(event) if is_file_edit(event) else frozenset(),
        )
    except Exception:
        logger.warning("batch guard: could not classify a tool call", exc_info=True)
        window.mark_unrecorded(call_id)


def note_text(window: BatchWindow | None, text: Any) -> None:
    """Feed the model's streamed text into *window*. Never raises."""
    if window is not None and isinstance(text, str) and text:
        try:
            window.note_text(text)
        except Exception:
            logger.debug("batch guard: could not read model text", exc_info=True)


def note_prompt(window: BatchWindow | None, prompt: Any) -> None:
    """Feed a prompt (a string or ACP content blocks) into *window*. Never raises."""
    if window is None:
        return
    try:
        if isinstance(prompt, str):
            window.note_prompt(prompt)
        elif isinstance(prompt, list):
            window.note_prompt(
                "\n".join(
                    b["text"]
                    for b in prompt
                    if isinstance(b, dict) and isinstance(b.get("text"), str)
                )
            )
    except Exception:
        logger.debug("batch guard: could not read a prompt", exc_info=True)


def mark_resumed(window: BatchWindow | None) -> None:
    """*window*'s session was loaded with history it did not see."""
    if window is not None:
        window.mark_resumed()


async def refresh_feeding(window: BatchWindow | None) -> None:
    """Read ``hooks.batch_write_guard`` off the event loop and tell *window*
    whether to collect tokens. The transports call it before each prompt is
    sent. Never raises."""
    if window is None or not window._gated:
        return
    try:
        enabled, _extra = await asyncio.to_thread(guard_settings)
    except Exception:
        logger.debug("batch guard: could not read the setting", exc_info=True)
        enabled = False
    window.set_feeding(enabled)


def update_text(update: Any) -> str:
    """A ``tool_call_update``'s result text, bounded, for :func:`note_settled`.
    One character past the scan bound is kept, so a cut result still reads as
    longer than the bound and marks the seen set incomplete."""
    if not isinstance(update, dict):
        return ""
    body = update.get("content") or update.get("rawOutput") or ""
    try:
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, default=str)
    except (TypeError, ValueError, RecursionError):
        return ""
    return text[: MAX_SCANNED_TEXT_CHARS + 1]


#: Refusal reasons a transport keeps for the caller of ``approve_tool`` to read.
#: An entry is taken once; a caller that never asks leaves at most this many per store.
MAX_KEPT_REFUSALS = 64

#: (transport attribute, transport read method) per refuser. Separate stores keep a
#: floor refusal from being read as a guard refusal by consumers that settle by cause.
BATCH_REFUSALS = ("_batch_refusals", "take_batch_refusal")
FLOOR_REFUSALS = ("_floor_refusals", "take_floor_refusal")


def keep_refusal(
    transport: Any, request_id: Any, reason: str, *, store: tuple[str, str] = BATCH_REFUSALS
) -> None:
    attr = store[0]
    kept = getattr(transport, attr, None)
    if not isinstance(kept, dict):
        kept = {}
        try:
            setattr(transport, attr, kept)
        except Exception:
            return
    key = _refusal_key(request_id)
    if not key:
        return
    while len(kept) >= MAX_KEPT_REFUSALS:
        kept.pop(next(iter(kept)))
        logger.debug(
            "dropped the oldest kept refusal reason in %s (cap %d)", attr, MAX_KEPT_REFUSALS
        )
    kept[key] = reason


def _refusal_key(request_id: Any) -> str:
    """The bounded key a kept refusal is held under: a backend-authored request id
    goes through :func:`liveness_key`, which keeps a short id and digests a long
    one, at retention and at lookup alike."""
    return liveness_key(str(request_id))


def take_refusal(
    transport: Any, request_id: Any, *, store: tuple[str, str] = BATCH_REFUSALS
) -> str | None:
    """The reason kept in *store* for refusing *request_id* on *transport*, taken once.

    ``approve_tool`` answers a guard refusal with ``False``, as it answers a
    security-floor refusal; a caller that settles requests by cause
    (``tool_permission``) reads the guard's store here to tell the two apart."""
    kept = getattr(transport, store[0], None)
    if not isinstance(kept, dict):
        return None
    reason = kept.pop(_refusal_key(request_id), None)
    return reason if isinstance(reason, str) else None


def take_client_refusal(
    client: Any, request_id: Any, *, store: tuple[str, str] = BATCH_REFUSALS
) -> str | None:
    """The reason kept in *store* for the approval of *request_id* ``client`` just
    refused, taken once, or ``None``.

    The single owner of asking a client for its kept reason: a provider that wraps
    the transport forwards ``take_batch_refusal`` to the transport holding the
    reason, a client without the method has nothing to say, and a non-string answer
    is read as nothing. Both the audit consumers (through :func:`refusal_outcome`)
    and ``tool_permission`` call this rather than repeat the steps.
    """
    take = getattr(client, store[1], None)
    if take is None:
        return None
    reason = take(request_id)
    return reason if isinstance(reason, str) else None


def refusal_outcome(reason: str | None) -> tuple[str, dict[str, str] | None]:
    """The SEL ``(outcome, metadata)`` a consumer's row should carry for a request
    ``approve_tool`` answered ``False``.

    *reason* is what :func:`take_refusal` (``transport.take_batch_refusal``) returned
    for the request: a string when THIS guard refused it, ``None`` when the security
    floor did. A guard refusal records the guard's own outcome and mechanism, so the
    consumer's row is never read as a security-floor refusal; a floor refusal keeps
    the plain transport-floor label with no added metadata. The caller takes the
    reason once, so pass it here rather than letting this read (and clear) it again.
    """
    if reason is not None:
        return OUTCOME_REJECTED_BATCH_GUARD, {
            "mechanism": AUDIT_MECHANISM,
            "cause": cause_for(reason),
        }
    from kiro_crew.permission_floor import OUTCOME_REJECTED_TRANSPORT_FLOOR

    return OUTCOME_REJECTED_TRANSPORT_FLOOR, None


def note_refined(window: BatchWindow | None, event: Any) -> None:
    """Re-classify a member from a refinement that carries its shell command.
    A refinement for a call the window does not hold changes nothing."""
    if window is None:
        return
    call_id = str(getattr(event, "tool_call_id", "") or "")
    if liveness_key(call_id) not in window._members:
        return
    try:
        if runtime_fabric_on():
            from kiro_crew.acp import batch_guard_fabric  # noqa: PLC0415 -- on only

            batch_guard_fabric.refresh(window, call_id, event)
            return
        command = _command_of(event) if _is_shell_call(event) else ""
        # ``refresh`` keeps the held member when this update resolves no class
        # (a title-only or kind-only refinement), so a known read is never erased.
        window.refresh(
            call_id,
            classify(event),
            command,
            text=_input_text(event),
            creator=is_creator(event),
        )
    except Exception:
        logger.debug("batch guard: could not refresh a member", exc_info=True)


def note_settled(window: BatchWindow | None, call_id: str, output: Any = "") -> None:
    """*call_id* reached a terminal status; *output* is its result text."""
    if window is not None and call_id:
        try:
            window.settled(call_id, output if isinstance(output, str) else "")
        except Exception:
            logger.debug("batch guard: could not settle a member", exc_info=True)


def note_child_call(window: BatchWindow | None, call_id: Any) -> None:
    """Take a native sub-agent's call out of *window* (:meth:`BatchWindow.forget`)."""
    if window is not None and isinstance(call_id, str) and call_id:
        window.forget(call_id)


def note_printed(window: BatchWindow | None, call_id: str, output: Any = "") -> None:
    """*call_id* streamed *output* before its terminal update; the call stays open."""
    if window is not None and call_id:
        try:
            window.printed(call_id, output if isinstance(output, str) else "")
        except Exception:
            logger.debug("batch guard: could not record a result", exc_info=True)


# ── Approval ──

#: KAS runs the calls of one batch in no fixed order, so a shell command can start
#: before a file write announced ahead of it has finished. KAS also asks one
#: permission at a time, so holding the command until the write lands would
#: block the write's own request; the command is refused instead.
# shortcut: KAS only, where the race was measured; drop the rule once KAS runs a
# batch's mutating calls in order.

#: The refusal for a shell command batched after an unfinished file write.
WRITE_RUN_REFUSAL = (
    "Blocked by the batch guard: the file write in this same step has not finished. "
    "Nothing ran. Run this command again in your next step."
)


def cause_for(reason: str) -> str:
    """The deny cause of a batch-guard refusal *reason*."""
    if reason == WRITE_RUN_REFUSAL:
        return DENY_CAUSE_BATCH_WRITE_RUN
    return DENY_CAUSE_BATCH_READ_WRITE


def _backend_of(transport: Any) -> str:
    """The ACP backend id of a client (``backend``) or a session handle (its
    runtime's ``acp_backend``)."""
    try:
        value = getattr(transport, "backend", None)
        if not isinstance(value, str):
            value = getattr(getattr(transport, "_runtime", None), "acp_backend", None)
    except Exception:
        value = None
    return value if isinstance(value, str) else ""


def _settings_of(config: Any) -> tuple[bool, tuple[str, ...]]:
    """:func:`guard_settings` of a loaded *config*."""
    from kiro_crew import hooks as hooks_mod

    if getattr(config, "_base_unreadable", False) or getattr(config, "_overlay_unreadable", False):
        logger.debug("batch guard: config.json unreadable; guard off")
        return False, ()
    hooks = hooks_mod.HooksConfig.from_dict(config.hooks)
    return hooks.batch_write_guard, tuple(hooks.batch_write_guard_commands)


def guard_settings() -> tuple[bool, tuple[str, ...]]:
    """``(enabled, extra write-command prefixes)`` from the ``hooks`` section.

    ``hooks.batch_write_guard`` (on unless ``false``) turns the guard on;
    ``hooks.batch_write_guard_commands``
    adds the operator's own write-command prefixes to the shell table. Off, with no
    extras, when config cannot be read: a load error, or a ``config.json`` (or its
    overlay) the load could not read, whose ``hooks`` came back empty and so could
    not carry an operator's ``false``. Every batched approval asks, so the config is
    built again only after one of its files changed.
    """
    try:
        from kiro_crew.config import KiroCrewConfig, load_memo

        return load_memo.memoized("batch_guard.settings", KiroCrewConfig.load, _settings_of)
    except Exception:
        logger.debug("batch guard: config unreadable; guard off", exc_info=True)
        return False, ()


async def screen_approval(transport: Any, event: Any) -> str | None:
    """The guard's refusal for approving *event* on *transport*, or ``None``.

    When it refuses, the reason has already been steered into the running turn,
    so the caller only audits and rejects. The window must hold the call and at
    least one other member before config is read; then the call and its peers
    are classified with the operator's extra write commands.
    """
    window = getattr(transport, "_batch_window", None)
    if window is None or event is None:
        return None
    call_id = str(getattr(event, "tool_call_id", "") or "")
    # Every approval, a read's included, refreshes the call's own member: the
    # permission request may resolve a tool its tool_call frame named only by
    # server, and a later write in the batch is judged against that.
    key = liveness_key(call_id)
    # A call whose arguments could not be recorded cannot be judged: a write
    # among them is refused (fail closed), not judged on a stale or missing record.
    unjudged = key in window._unrecorded
    try:
        if runtime_fabric_on():
            from kiro_crew.acp import batch_guard_fabric  # noqa: PLC0415 -- on only

            klass = batch_guard_fabric.refresh(window, call_id, event)
        else:
            command = _command_of(event) if _is_shell_call(event) else ""
            window.refresh(
                call_id,
                classify(event),
                command,
                text=_input_text(event),
                creator=is_creator(event),
            )
    except Exception:
        logger.warning("batch guard: could not refresh a member", exc_info=True)
        unjudged = True
    member = key in window._members
    if not member and not unjudged:
        return None
    # An unrecorded call's batch is the calls still open beside it: a finished
    # batch's members do not make a solo call batched.
    if (len(window) - 1 if member else len(window._open)) < 1:
        return None
    enabled, extra_write_commands = await asyncio.to_thread(guard_settings)
    if not enabled:
        return None
    reason: str | None
    if (
        _backend_of(transport) == ACP_BACKEND_KAS
        and _is_shell_call(event)
        and window.open_edit_before(call_id)
    ):
        reason = WRITE_RUN_REFUSAL
    elif unjudged:
        try:
            klass = classify(event, extra_write_commands)
        except Exception:
            klass = WRITE
        reason = UNJUDGED_REFUSAL if klass == WRITE else None
    elif runtime_fabric_on() and not extra_write_commands:
        reason = window.refusal_for(call_id, klass)
    else:
        reason = window.refusal_for(
            call_id, classify(event, extra_write_commands), extra_write_commands
        )
    if reason is None:
        return None
    from kiro_crew.deny_notice import host_reject_kwargs, steer_refusal_notice

    try:
        await steer_refusal_notice(
            transport,
            str(getattr(event, "title", "") or ""),
            reason,
            cause=cause_for(reason),
            # The reject that follows is reject() below, which sends this reason.
            reason_sent=bool(host_reject_kwargs(event, reason, cause=cause_for(reason))),
        )
    except asyncio.CancelledError:
        # A cancel here skips the caller's reject, and an unanswered permission
        # request wedges every later turn. Run the same audited reject from a
        # strongly referenced task, as _steer_host_deny does, and re-raise at once.
        from kiro_crew.llm_helpers_parts import tool_approval

        answer = asyncio.ensure_future(
            reject(
                transport,
                event,
                getattr(event, "request_id", ""),
                reason,
                session_key=getattr(transport, "_session_key", "") or "",
            )
        )
        tool_approval._orphan_rejects.add(answer)
        answer.add_done_callback(tool_approval._orphan_reject_done)
        window.settled(call_id)
        raise
    except Exception:
        logger.debug("batch guard: notice steer failed; the reject still runs", exc_info=True)
    keep_refusal(transport, getattr(event, "request_id", ""), reason)
    # A refused call never runs, and its own terminal update may never arrive:
    # settle it here, so the write the model resends alone starts a new batch.
    window.settled(call_id)
    return reason


def audit_refusal(
    event: Any, reason: str, *, request_id: str | int = "", session_key: str = ""
) -> None:
    """Record a batch-guard refusal under its own source, outcome and mechanism.

    Best-effort, like ``permission_floor.audit_refusal``, whose redaction it reuses;
    the row is never the floor's, so an operator can tell a timing refusal from a
    security one. It names the session, so ``debug_refusals`` lists it there.
    """
    from kiro_crew import permission_floor

    try:
        permission_floor.sel_mod.sel().log_tool_invocation(
            session_key=session_key,
            source=AUDIT_SOURCE,
            tool_name=permission_floor._redacted_label(getattr(event, "title", "")),
            tool_kind=permission_floor._redacted_label(getattr(event, "tool_kind", "")),
            outcome=OUTCOME_REJECTED_BATCH_GUARD,
            request_id=getattr(event, "request_id", "") or request_id,
            metadata={
                "reason": permission_floor.loggable_reason(reason),
                "mechanism": AUDIT_MECHANISM,
                "cause": cause_for(reason),
            },
        )
    except Exception:
        logger.debug("batch guard SEL audit failed", exc_info=True)


async def reject(
    transport: Any, event: Any, request_id: str | int, reason: str, *, session_key: str
) -> bool:
    """Answer a request :func:`screen_approval` refused: drop any mediated-secret
    grant minted for the call, log and audit it as the guard's, and reject it.
    Returns ``False``, what ``approve_tool`` returns for a refusal."""
    from kiro_crew import mediated_request_capability, permission_floor
    from kiro_crew.deny_notice import host_reject_kwargs

    mediated_request_capability.invalidate_for_gate_event(session_key, event)
    logger.warning(
        "approve_tool: batch guard refused req=%s: %s",
        permission_floor._redacted_label(str(request_id)),
        permission_floor.loggable_reason(reason),
    )
    await asyncio.to_thread(
        audit_refusal, event, reason, request_id=request_id, session_key=session_key
    )
    await transport.reject_tool(
        request_id, **host_reject_kwargs(event, reason, cause=cause_for(reason))
    )
    return False


# ── Auto-approval ──


#: Glob characters :func:`_glob_matches` does not read (classes, braces,
#: negation). A pattern carrying one is judged by the caller's *unread* answer.
_UNREAD_GLOB_CHARACTERS = frozenset("[]{}!")


def _glob_matches(pattern: str, resource: str, *, unread: bool) -> bool:
    """Whether the KAS ``<server>/<tool>`` resource glob *pattern* matches *resource*.

    ``**`` crosses path segments, ``*`` and ``?`` stay inside one, every other
    character is literal. A pattern with syntax this does not read answers
    *unread*, so each caller picks its fail-closed side.

    Matching walks the set of pattern positions once per resource character, so
    it costs at most len(pattern) * len(resource) steps. A regex would backtrack
    exponentially on a long run of ``*``, and this runs while every new
    session's spec is projected. Greedy two-pointer matching is not enough here:
    a segment ``*`` cannot cross ``/``, so a match may need an earlier ``**`` to
    take the slash instead.
    """
    if _UNREAD_GLOB_CHARACTERS.intersection(pattern):
        return unread
    if len(pattern) > _MEMO_MAX_CHARS or len(resource) > _MEMO_MAX_CHARS:
        return _glob_match_steps(pattern, resource)[0]
    return _read_glob_matches(pattern, resource)


#: The longest pattern or resource :func:`_read_glob_matches` keeps. A resource is
#: an MCP server's own tool name, so an oversized one is matched uncached instead
#: of pinning its text in the gateway: the cache then holds at most 4096 pairs of
#: this size.
_MEMO_MAX_CHARS = 256


@functools.lru_cache(maxsize=4096)
def _read_glob_matches(pattern: str, resource: str) -> bool:
    """:func:`_glob_match_steps`'s answer alone, memoized.

    A pure function of its two strings: it reads no file, setting or clock, so a
    cached answer is the answer. Each new session's projection matches the same
    hook and policy patterns against the same tool names again; the cache keeps
    that work to the first session. Bounded in entries and, through its caller,
    in the length of each string (:data:`_MEMO_MAX_CHARS`). The grant decision
    built on it (:func:`_auto_approved`) is not cached.
    """
    return _glob_match_steps(pattern, resource)[0]


def _glob_match_steps(pattern: str, resource: str) -> tuple[bool, int]:
    """Match a read glob as :func:`_glob_matches` does, and count the work.

    Returns whether *pattern* matches *resource* and how many pattern positions
    were examined, so a test can pin the bound without timing the call.
    """
    # Tokens: "**" any run, "*" a run inside one segment, "?" one non-slash
    # character, anything else a literal. A run of two or more stars is "**".
    tokens: list[str] = []
    i = 0
    while i < len(pattern):
        j = i
        while j < len(pattern) and pattern[j] == "*":
            j += 1
        if j > i:
            tokens.append("**" if j - i > 1 else "*")
            i = j
        else:
            tokens.append(pattern[i])
            i += 1

    def closure(states: set[int]) -> set[int]:
        # A star may match nothing, so the position after it is live too.
        out = set()
        for state in sorted(states):
            while state not in out:
                out.add(state)
                if state < len(tokens) and tokens[state] in ("*", "**"):
                    state += 1
                else:
                    break
        return out

    steps = 0
    states = closure({0})
    for ch in resource:
        step = set()
        for state in states:
            steps += 1
            if state == len(tokens):
                continue
            token = tokens[state]
            if token == "**" or (token == "*" and ch != "/"):
                step.add(state)
            elif (token == "?" and ch != "/") or token == ch:
                step.add(state + 1)
        if not step:
            return False, steps
        states = closure(step)
    return len(tokens) in states, steps


def _rule_matches(rule: dict[str, Any], resource: str, *, restrictive: bool) -> bool:
    """Whether *rule* covers the MCP *resource*, read as KAS reads it.

    A missing or empty ``match`` covers every resource. For a *restrictive* rule
    (``ask``, ``deny``) every reading fails toward covering, so an author's hold is
    never missed; for an ``allow`` it fails toward not covering, which only leaves
    the call to the engine as before.
    """
    match = rule.get("match")
    if isinstance(match, list) and match:
        patterns = [p for p in match if isinstance(p, str)]
        if not any(_glob_matches(p, resource, unread=restrictive) for p in patterns):
            return False
    elif match is not None and not isinstance(match, list):
        return restrictive
    exclude = rule.get("exclude")
    if isinstance(exclude, list):
        for p in exclude:
            if isinstance(p, str) and _glob_matches(p, resource, unread=not restrictive):
                return False
    return True


def _auto_approved(rules: list[Any], resource: str) -> bool:
    """Whether a KAS policy's *rules* run the MCP *resource* without a request.

    KAS resolves the most restrictive matching rule (``deny`` over ``ask`` over
    ``allow``), so the resource is auto-approved only when an ``allow`` matches it
    and no ``ask`` or ``deny`` does. ``all`` reaches MCP like ``mcp``.
    """
    from kiro_crew.acp.kas_permissions import META_CAPABILITY_EXPANSION

    allowed = False
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("capability"), str):
            continue
        if "mcp" not in META_CAPABILITY_EXPANSION.get(rule["capability"], (rule["capability"],)):
            continue
        effect = rule.get("effect")
        if effect == "allow":
            allowed = allowed or _rule_matches(rule, resource, restrictive=False)
        elif _rule_matches(rule, resource, restrictive=True):
            # ``ask``, ``deny`` and any effect this does not know hold the call.
            return False
    return allowed


def withhold_write_auto_approval(
    policy: dict[str, Any] | None,
    *,
    audit_decision: Callable[[str, str, str], None] = lambda refs, outcome, reason: None,
    agent_id: str = "",
) -> tuple[dict[str, Any] | None, list[str]]:
    """*policy* with an ``ask`` for every write-class MCP tool it auto-approves,
    and the ``@server/tool`` refs of those writes.

    A KAS ``allow`` makes the engine run a call with no permission request, so
    :func:`screen_approval` never sees it. With ``hooks.batch_write_guard`` on,
    each tool of :data:`_WRITE_MCP_TOOLS` the policy auto-approves gets an exact
    ``ask``, which outranks the ``allow`` (the derived one and any the author's
    block relayed), so the call comes back as a request. Every other tool,
    read-class ones included, keeps its auto-approval, a ``kirocrew-core/*`` grant
    too: the ``ask`` names one resource, not the server.

    The returned refs are what the spec granted: the gate's ``batch-guard-grant``
    row answers them without a prompt, and this guard then refuses only the one
    batched with a read. A write the policy did not auto-approve (no grant, or an
    ``ask`` or ``deny`` of the author's own) is not returned, so it asks as before.
    With the guard off, *policy* comes back unchanged with no refs.

    shortcut: this covers the KAS projection only. A kiro-cli session runs a spec
    file whose ``allowedTools`` kiro-cli approves itself, so its writes stay unseen;
    withhold them in the skill view when a kiro-cli host turns the guard on.
    """
    # Every start projects the agent again: say the verdict once, again on a change.
    verdict = ("batch guard", agent_id)
    enabled, _extra = guard_settings()
    rules = policy.get("rules") if isinstance(policy, dict) else None
    if not enabled or not isinstance(rules, list):
        verdict_log.end(logger, verdict)
        return policy, []
    resources = sorted(
        f"{server}/{tool}"
        for server, tool in _WRITE_MCP_TOOLS
        if _auto_approved(rules, f"{server}/{tool}")
    )
    if not resources:
        verdict_log.end(logger, verdict)
        return policy, []
    refs = [f"@{r}" for r in resources]
    verdict_log.say(
        logger,
        verdict,
        "agent %r: not auto-approving %s on this backend -- the batch write guard "
        "is on and judges each such call on its permission request",
        agent_id,
        ", ".join(refs),
    )
    for ref in refs:
        audit_decision(ref, "withheld", "the batch write guard judges it")
    from kiro_crew.acp.kas_permissions import _chunked_rules

    out = dict(policy) if isinstance(policy, dict) else {}
    out["rules"] = [*rules, *_chunked_rules("mcp", "ask", resources)]
    return out, refs
