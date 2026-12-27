"""Fence: whoever writes a chat's transcript tells the caches so.

``ConversationLog._invalidate_cache`` is the one place where a chat that turned private
or was closed loses the text a message search keeps in memory
(``message_search_rows.written``), and where every cached read of the file ends. A writer
that skips it leaves both behind, so each function that writes a transcript calls it after
its last write, or is named below with the reason it need not. Not seen: a function that is
handed the path and builds no metadata line, and a path from ``self._path``.
"""

from __future__ import annotations

import ast
import pathlib
import re
from collections.abc import Iterator

import pytest
from source_corpus import parsed_candidates

SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
REPORT = "_invalidate_cache"
#: Calls that write a transcript and nothing else.
TRANSCRIPT_WRITERS = frozenset(
    {"append_tail", "rewrite_head_streaming", "rewrite_transcript", "write_payload"}
)
#: Calls that write any file: a transcript when the function also builds a metadata line
#: or takes the path from a conversation log.
FILE_WRITERS = frozenset(
    {
        "append_line",
        "atomic_write",
        "publish_replacement",
        "rename_with_retry",
        "replace_with_retry",
        "replace_with_retry_checked",
        "write_bytes",
        "write_text",
    }
)
_LOG = re.compile(r"(^|[._])log$")
_WRITE_MODE = re.compile(r"[wax+]")

#: ``(module under src/, function)`` that writes a transcript and does not report it.
#: Keep this sorted; a stale entry fails too.
NOT_REPORTED = frozenset(
    {
        # Its one caller, ``_migrate_one``, reports the merged file.
        ("kiro_crew/channel_transcript_migration.py", "_write_merged"),
        # An import writes a new file under a name minted for it, so no row of it is
        # kept; the save right after reports it.
        ("kiro_crew/dashboard/session_transfer_install.py", "_write_import_prefix"),
        # A benchmark's generated files in a folder of its own.
        ("kiro_crew/eval/bench/session_recall.py", "_write_sessions"),
    }
)


def _name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def _writes_a_file(call: ast.Call) -> bool:
    """A call of ``FILE_WRITERS``, ``os.replace`` / ``os.rename``, or an ``open`` to write."""
    name = _name(call)
    if name in ("replace", "rename"):
        return isinstance(call.func, ast.Attribute) and ast.unparse(call.func.value) == "os"
    if name == "open":
        modes = [*call.args, *(kw.value for kw in call.keywords if kw.arg == "mode")]
        return any(
            isinstance(mode, ast.Constant)
            and isinstance(mode.value, str)
            and len(mode.value) <= 3
            and bool(_WRITE_MODE.search(mode.value))
            for mode in modes
        )
    return name in FILE_WRITERS


def _is_metadata_line(node: ast.AST) -> bool:
    return isinstance(node, ast.Dict) and any(
        isinstance(key, ast.Constant)
        and key.value == "_type"
        and isinstance(value, ast.Constant)
        and value.value == "metadata"
        for key, value in zip(node.keys, node.values)
    )


def _is_log_path(call: ast.Call) -> bool:
    func = call.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "_path"
        and bool(_LOG.search(ast.unparse(func.value)))
    )


def _outer_functions(tree: ast.AST) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every function that is not inside another one."""
    stack: list[ast.AST] = [tree]
    while stack:
        for child in ast.iter_child_nodes(stack.pop()):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield child
            else:
                stack.append(child)


def unreported(tree: ast.AST) -> list[str]:
    """The functions of *tree* that write a transcript and do not report it after."""
    out = []
    for function in _outer_functions(tree):
        nodes = list(ast.walk(function))
        calls = [node for node in nodes if isinstance(node, ast.Call)]
        of_a_chat = any(map(_is_metadata_line, nodes)) or any(map(_is_log_path, calls))
        writes = [
            call.lineno
            for call in calls
            if _name(call) in TRANSCRIPT_WRITERS or (of_a_chat and _writes_a_file(call))
        ]
        reports = [call.lineno for call in calls if _name(call) == REPORT]
        if writes and max(reports, default=0) < max(writes):
            out.append(function.name)
    return out


def _found() -> set[tuple[str, str]]:
    return {
        (path.relative_to(SRC).as_posix(), name)
        for path, _text, tree in parsed_candidates(
            require_any=[*sorted(TRANSCRIPT_WRITERS), "._path(", '"_type"'],
            skip_syntax_errors=False,
        )
        for name in unreported(tree)
    }


def test_every_transcript_writer_reports_its_write():
    found = _found()
    assert not sorted(found - NOT_REPORTED), (
        "these write a chat's transcript without calling ConversationLog._invalidate_cache "
        "after it, so a chat they make private or close keeps its text in memory. Write "
        "through update_metadata, update_metadata_if or append, or call it under the lock"
    )
    assert not sorted(NOT_REPORTED - found), "NOT_REPORTED names writers that are gone"


@pytest.mark.parametrize(
    "body",
    [
        "rewrite_transcript(path, text)",
        "log._invalidate_cache(key)\n    rewrite_transcript(path, text)",
        "atomic_write(self._log._path(key), text)",
        "state.conversation_log._path(key).write_text(text)",
        "os.replace(tmp, log._path(key))",
        "open(log._path(key), 'r+b').write(line)",
        "line = {'_type': 'metadata', 'memory_mode': mode}\n    replace_with_retry(tmp, path)",
    ],
)
def test_the_fence_sees_a_writer_that_does_not_report(body):
    assert unreported(ast.parse(f"def writes():\n    {body}\n")) == ["writes"]


@pytest.mark.parametrize(
    "body",
    [
        "rewrite_transcript(path, text)\n    log._invalidate_cache(key)",
        "atomic_write(self._path(key), text)",
        "return log._path(key).read_text()",
        "return open(log._path(key), 'rb').read()",
    ],
)
def test_the_fence_passes_a_reported_write_and_other_files(body):
    assert unreported(ast.parse(f"def writes():\n    {body}\n")) == []
