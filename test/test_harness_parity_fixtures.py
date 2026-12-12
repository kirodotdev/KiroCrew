"""Shared fixtures for the harness-parity test modules.

Split out of ``test_harness_parity.py`` so the H6 completeness module
(``test_harness_parity_h6.py``) and the original module share one definition
instead of importing each other. Both stay under the 2,000-line cap.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock

from kiro_crew.acp import runtime as acp_runtime

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _handle_for(backend: str):
    """A session handle whose runtime names *backend* — enough for every answer here."""
    import asyncio

    rt = MagicMock()
    rt.acp_backend = backend
    return acp_runtime.AcpSessionHandle("s-parity", asyncio.Queue(), rt)


def _runtime_for(backend: str):
    return acp_runtime.AcpRuntime(work_dir="/tmp", acp_backend=backend)


_SELECT_ONLY_SESSION_RESP = {
    "configOptions": [{"id": "model", "type": "select", "options": [{"value": "some-model"}]}]
}


_DENY_SET_NON_ENFORCEMENT = frozenset(
    {"__init__", "_reset_state", "_resolve_session_mcp_servers", "_judges_permission_requests"}
)


def _deny_set_readers(cls, attr: str) -> set[str]:
    """Methods of *cls* that reference *attr*."""
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(cls)))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Attribute) and child.attr == attr:
                found.add(node.name)
    return found
