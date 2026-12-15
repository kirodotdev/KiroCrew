"""The lazy launcher's copy of the shim's Windows command lookup stays the same code.

``kas_mcp_lazy`` runs as a file with ``-I -S`` and imports nothing of the package, and
main's ``kas_env_shim`` must not import that fabric-only module, so each holds its own
``windows_child_command``.
"""

from __future__ import annotations

import ast
import inspect

from kiro_crew import kas_env_shim, kas_mcp_lazy


def _body_without_docstring(fn: object) -> str:
    node = ast.parse(inspect.getsource(fn)).body[0]
    assert isinstance(node, ast.FunctionDef)
    return ast.dump(ast.Module(body=node.body[1:], type_ignores=[]))


def test_the_two_windows_lookups_are_the_same_code() -> None:
    assert _body_without_docstring(kas_mcp_lazy.windows_child_command) == (
        _body_without_docstring(kas_env_shim.windows_child_command)
    )


def test_main_shim_does_not_load_the_lazy_launcher() -> None:
    source = inspect.getsource(kas_env_shim)
    assert "kas_mcp_lazy" not in source
