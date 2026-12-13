#!/usr/bin/env python3
"""Report internal BYO Python import edges without importing the application."""
from __future__ import annotations

import argparse
import ast
import json
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY_POINTS = (
    "kiro_byo.__main__", "kiro_byo.acp.acp_server", "kiro_byo.acp.acp_adapter",
    "kiro_byo.bootstrap_patch", "backend.routes", "kiro_byo.web_ui",
)


def project_modules(root: Path) -> dict[str, Path]:
    paths = {}
    for directory in (root / "src/kiro_byo", root / "backend"):
        for path in directory.rglob("*.py"):
            parts = list(path.relative_to(directory.parent).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            paths[".".join(parts)] = path
    return paths


class ImportEdges(ast.NodeVisitor):
    def __init__(self, source: str, path: Path, modules: dict[str, Path]) -> None:
        self.source = source
        package = source if path.name == "__init__.py" else source.rpartition(".")[0]
        self.package = "Core." + package if source.startswith("backend") else package
        self.modules = modules
        self.scope = "eager"
        self.edges: set[tuple[str, str, int]] = set()
        self.dynamic: list[dict[str, str | int]] = []

    def add(self, target: str, node: ast.AST) -> None:
        if target.startswith("Core."):
            target = target.removeprefix("Core.")
        if target.startswith("src."):
            target = target.removeprefix("src.")
        if target != self.source and target in self.modules:
            self.edges.add((target, self.scope, node.lineno))

    def visit_Import(self, node: ast.Import) -> None:
        for name in node.names:
            self.add(name.name, node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = node.module or ""
        if node.level:
            base = resolve_name("." * node.level + base, self.package)
        self.add(base, node)
        for item in node.names:
            self.add(f"{base}.{item.name}", node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        previous = self.scope
        self.scope = "local"
        self.generic_visit(node)
        self.scope = previous

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(self, node: ast.If) -> None:
        if ast.unparse(node.test) not in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}:
            self.generic_visit(node)
            return
        previous = self.scope
        self.scope = "type-checking"
        for statement in node.body:
            self.visit(statement)
        self.scope = previous
        for statement in node.orelse:
            self.visit(statement)

    def visit_Call(self, node: ast.Call) -> None:
        function = ast.unparse(node.func)
        if function in {"import_module", "importlib.import_module", "importlib.util.spec_from_file_location", "__import__"}:
            self.dynamic.append({"line": node.lineno, "scope": self.scope, "call": ast.unparse(node)})
            if function != "importlib.util.spec_from_file_location" and node.args:
                argument = node.args[0]
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    self.add(argument.value, node)
        self.generic_visit(node)


def reachable(graph: dict, roots: tuple[str, ...], *, eager_only: bool = False) -> list[str]:
    seen = set()
    pending = list(roots)
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        pending.extend(row["target"] for row in graph[name]["imports"]
                       if row["scope"] != "type-checking" and (not eager_only or row["scope"] == "eager"))
    return sorted(seen)


def audit(root: Path) -> dict:
    modules = project_modules(root)
    graph = {}
    for name, path in sorted(modules.items()):
        visitor = ImportEdges(name, path, modules)
        visitor.visit(ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path)))
        graph[name] = {
            "path": path.relative_to(root).as_posix(),
            "imports": [{"target": target, "scope": scope, "line": line}
                        for target, scope, line in sorted(visitor.edges)],
            "dynamic_loads": visitor.dynamic,
        }
    acp = reachable(graph, ("kiro_byo.acp.acp_server",))
    return {
        "entry_points": list(ENTRY_POINTS),
        "acp_eager": reachable(graph, ("kiro_byo.acp.acp_server",), eager_only=True),
        "acp_reachable": acp,
        "all_entry_points_reachable": reachable(graph, ENTRY_POINTS),
        "nodes": graph,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    outcome = audit(args.root.resolve())
    args.output.write_text(json.dumps(outcome, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: len(value) for key, value in outcome.items()}))


if __name__ == "__main__":
    main()
