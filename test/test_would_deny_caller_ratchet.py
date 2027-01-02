"""Ratchet: only a caller that classifies an already-enforced deny may read ``would_deny``.

``security.would_deny`` returns ``is_denied``'s decision with the audit emitters
muted, so it writes no ``deny_event``, ``deny_exception`` or ``push_allowed`` row.
That is right for a caller that only labels a denial the enforcing ``is_denied``
call already decided and audited. A caller that ENFORCES a deny with it would
refuse a tool call and leave nothing in the security event log, so this test
fails any reference to ``would_deny`` in ``src/kiro_crew`` outside the allowlist
below. A new speculative caller adds its function to the allowlist with its reason
in the PR; an enforcing caller uses ``is_denied``.

A reference is any load of the name: a call, a callback (``check = would_deny``),
a ``getattr(module, "would_deny")`` and an import that renames it. Imports under
the name itself and the facade's export tables are not uses. A scanner that stops
matching reports zero offenders, which reads like success, so the scan is run
against planted sources and must still find the allowlisted caller in the tree.
"""

from __future__ import annotations

import ast
import functools
import unicodedata
from pathlib import Path

import pytest
import source_corpus

_NAME = "would_deny"
_SRC = Path("src") / "kiro_crew"

#: Functions allowed to read ``would_deny``, by file. Each labels a deny the
#: enforcing ``is_denied`` call already audited, and must not decide one itself.
_SPECULATIVE_CALLERS: dict[str, frozenset[str]] = {
    # Classifies a regex deny the resolver already enforced as policy state or a block.
    "src/kiro_crew/llm_helpers_parts/tool_approval.py": frozenset(
        {"_resolve_permission._regex_deny_mechanism"}
    ),
    # Keeps the card of a sub-agent's call that a row names. It refuses nothing and allows
    # nothing: the gate's ``is_denied`` decides and audits every call before this is asked.
    "src/kiro_crew/subagent_manager/calls_that_ask.py": frozenset({"command_asks"}),
}


class _References(ast.NodeVisitor):
    """Collect ``(qualname, line)`` for every use of ``would_deny`` in one module."""

    def __init__(self) -> None:
        self.scope: list[str] = []
        self.found: list[tuple[str, int]] = []

    def _record(self, node: ast.expr | ast.stmt) -> None:
        self.found.append((".".join(self.scope) or "<module>", node.lineno))

    def _visit_scope(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = _visit_scope
    visit_AsyncFunctionDef = _visit_scope
    visit_ClassDef = _visit_scope

    def visit_Name(self, node: ast.Name) -> None:
        if node.id == _NAME and isinstance(node.ctx, ast.Load):
            self._record(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == _NAME and isinstance(node.ctx, ast.Load):
            self._record(node)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if (
            isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == _NAME
        ):
            self._record(node)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if any(alias.name == _NAME and alias.asname not in (None, _NAME) for alias in node.names):
            self._record(node)


def references(text: str) -> list[tuple[str, int]]:
    """Every use of ``would_deny`` in *text*, as ``(enclosing qualname, line)``."""
    # CPython NFKC-folds identifiers, so a homoglyph spelling is the name in the AST.
    if _NAME not in unicodedata.normalize("NFKC", text):
        return []
    visitor = _References()
    visitor.visit(ast.parse(text))
    return visitor.found


def offenders(rel: str, text: str) -> list[str]:
    """The uses in *rel* that sit outside its allowlisted functions."""
    allowed = _SPECULATIVE_CALLERS.get(rel, frozenset())
    return [
        f"{rel}:{line} in {qualname}"
        for qualname, line in references(text)
        if qualname not in allowed
    ]


@functools.cache
def _tree_references() -> dict[str, frozenset[str]]:
    """Each ``src/kiro_crew`` file that reads ``would_deny``, with the functions that do."""
    root = source_corpus.repo_root()
    src = root / _SRC
    found: dict[str, frozenset[str]] = {}
    with source_corpus.untraced():
        for path in source_corpus.repo_files_named(".py"):
            if not path.is_relative_to(src):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            refs = references(text)
            if refs:
                found[path.relative_to(root).as_posix()] = frozenset(q for q, _ in refs)
    return found


def test_only_the_allowlisted_callers_read_would_deny() -> None:
    bad = [
        f"{rel} in {qualname}"
        for rel, qualnames in sorted(_tree_references().items())
        for qualname in sorted(qualnames - _SPECULATIVE_CALLERS.get(rel, frozenset()))
    ]
    assert not bad, (
        "would_deny writes no audit row, so a deny enforced with it leaves no trace in "
        "the security event log. Enforce with is_denied; a caller that only labels a "
        "deny is_denied already enforced goes in _SPECULATIVE_CALLERS with its reason:\n"
        + "\n".join(bad)
    )


def test_every_allowlisted_caller_still_reads_would_deny() -> None:
    found = _tree_references()
    stale = [
        f"{rel} in {qualname}"
        for rel, qualnames in sorted(_SPECULATIVE_CALLERS.items())
        for qualname in sorted(qualnames - found.get(rel, frozenset()))
    ]
    assert not stale, (
        "these allowlisted functions no longer read would_deny (or the scan stopped "
        "seeing them). Remove their _SPECULATIVE_CALLERS entries:\n" + "\n".join(stale)
    )


_TOOL_APPROVAL = "src/kiro_crew/llm_helpers_parts/tool_approval.py"

_ENFORCING = {
    "call": "from kiro_crew.security import would_deny\n"
    "def gate(cmd):\n    if would_deny(cmd):\n        raise PermissionError(cmd)\n",
    "facade_attribute": "from kiro_crew import security\n"
    "def gate(cmd):\n    return security.would_deny(cmd) is None\n",
    "owner_attribute": "from kiro_crew.security import deny_gate\n"
    "async def gate(cmd):\n    return not deny_gate.would_deny(cmd)\n",
    "callback": "from kiro_crew.security import would_deny\nCHECK = would_deny\n",
    "getattr": "from kiro_crew import security\n"
    "def gate(cmd):\n    return getattr(security, 'would_deny')(cmd)\n",
    "renamed_import": "from kiro_crew.security import would_deny as check\n",
    "method": "from kiro_crew import security\n"
    "class Gate:\n    def allow(self, cmd):\n        return not security.would_deny(cmd)\n",
}


@pytest.mark.parametrize("shape", sorted(_ENFORCING))
def test_a_planted_enforcing_use_is_an_offender(shape: str) -> None:
    assert offenders("src/kiro_crew/planted.py", _ENFORCING[shape])


def test_an_allowlisted_file_still_fails_a_use_outside_its_function() -> None:
    source = _ENFORCING["call"] + (
        "async def _resolve_permission():\n"
        "    def _regex_deny_mechanism(probe):\n"
        "        return would_deny(probe)\n"
    )
    assert offenders(_TOOL_APPROVAL, source) == [f"{_TOOL_APPROVAL}:3 in gate"]


def test_imports_exports_and_the_definition_are_not_uses() -> None:
    source = (
        "from kiro_crew.security.deny_gate import is_denied, would_deny\n"
        "_LAZY = {'would_deny': 'deny_gate'}\n"
        "__all__ = ('would_deny',)\n"
        "def would_deny(tool_name):\n    return None\n"
        "OUTCOME = 'would_deny'\n"
    )
    assert offenders("src/kiro_crew/security/planted.py", source) == []
