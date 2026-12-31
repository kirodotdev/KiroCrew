"""Every reader of a deploy request's ``local_dir``, and why its use is safe.

The ``local_dir`` charset refuses control characters only, because no reader puts the
value into a shell, a URL or unescaped HTML. A new reader must be listed here, after
checking it keeps that true; until then this test fails.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "kiro_crew"
WEBSITE_SRC = ROOT / "website" / "src"

#: Every function in the deploy and MCP tool packages that reads ``local_dir``.
_PYTHON_READERS = {
    "deploy/handlers_sites.py::_do_deploy": (
        "checks it, then only filesystem calls: normpath, resolve, containment, the"
        " sensitive-path walk and the staged copy; its error text goes out as JSON"
    ),
    "deploy/handlers.py::_handle_pending_confirm": (
        "repeats the filesystem checks at confirm time and hands it back to _do_deploy"
    ),
    "deploy/pending.py::add_pending": "stores it in a pending entry, served redacted as JSON",
    "mcp_tools/artifacts.py::deploy_artifact": (
        "forwards it to the deploy route, stores it in a pending entry and echoes it"
        " in the tool's text reply"
    ),
    "mcp_tools/catalog/artifacts.py::schemas": "describes the field in the tool schema",
}

#: Every dashboard source file that names ``local_dir``.
_WEBSITE_READERS = {
    "pages/ArtifactDeployPage.tsx": "renders a pending entry's local_dir as React text",
}


def _names_local_dir(node: ast.AST) -> bool:
    return (
        (isinstance(node, ast.Name) and node.id == "local_dir")
        or (isinstance(node, ast.Attribute) and node.attr == "local_dir")
        or (isinstance(node, ast.Constant) and node.value == "local_dir")
        or (isinstance(node, ast.arg) and node.arg == "local_dir")
    )


def test_every_python_reader_of_local_dir_is_listed():
    readers = set()
    for package in ("deploy", "mcp_tools"):
        for module in sorted((SRC / package).rglob("*.py")):
            text = module.read_text(encoding="utf-8")
            if "local_dir" not in text:
                continue
            for function in ast.walk(ast.parse(text)):
                if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                    _names_local_dir(node) for node in ast.walk(function)
                ):
                    readers.add(f"{module.relative_to(SRC).as_posix()}::{function.name}")

    assert readers == set(_PYTHON_READERS)


def test_every_dashboard_file_naming_local_dir_is_listed():
    files = {
        path.relative_to(WEBSITE_SRC).as_posix()
        for path in sorted(WEBSITE_SRC.rglob("*.ts*"))
        if ".test." not in path.name
        and "__tests__" not in path.parts
        and "test" not in path.relative_to(WEBSITE_SRC).parts[:1]
        and "local_dir" in path.read_text(encoding="utf-8")
    }

    assert files == set(_WEBSITE_READERS)
