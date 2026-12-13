"""Code-structure intelligence with an optional Tree-sitter backend.

Tree-sitter is deliberately an adapter, not a hard import at process startup.
KiroCrew in-gateway Apps share Crew's interpreter and the App Kit does not
install arbitrary Python wheel dependencies for hook backends.  When the
Tree-sitter packages are available we use them for Python/JavaScript/TypeScript;
without them, Python symbol/overview requests fall back to stdlib ``ast`` and
Tree-sitter-only queries fail explicitly instead of pretending parity.
"""
from __future__ import annotations

import ast
import codecs
import io
import tokenize
import threading
import importlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from ..sandbox import WorkspaceSandboxBackend


class CodeIntelligenceError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class CodeSymbol:
    name: str
    kind: str
    start_line: int
    end_line: int
    parent: str = ""
    node_type: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "parent": self.parent or None,
            "node_type": self.node_type or None,
        }


_LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".pyi": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
}


class _TreeSitterAdapter:
    def __init__(self) -> None:
        try:
            tree_sitter = importlib.import_module("tree_sitter")
        except ImportError as exc:
            raise CodeIntelligenceError(
                "Tree-sitter runtime is not installed. Install Kiro BYO's code-intel extra "
                "into the Python environment that runs KiroCrew."
            ) from exc
        self.Language = getattr(tree_sitter, "Language")
        self.Parser = getattr(tree_sitter, "Parser")
        self.Query = getattr(tree_sitter, "Query")
        self.QueryCursor = getattr(tree_sitter, "QueryCursor")
        try:
            self._grammar_modules = {
                "python": importlib.import_module("tree_sitter_python"),
                "javascript": importlib.import_module("tree_sitter_javascript"),
                "typescript": importlib.import_module("tree_sitter_typescript"),
                "tsx": importlib.import_module("tree_sitter_typescript"),
            }
        except ImportError as exc:
            raise CodeIntelligenceError(
                "Tree-sitter core is installed but one or more Kiro BYO code-intel grammars are missing. "
                "Install the complete code-intel extra into the Python environment that runs KiroCrew."
            ) from exc
        self._languages: dict[str, Any] = {}
        # Capability honesty: loading the Python package names is not enough.
        # Validate every grammar capsule against the installed Tree-sitter ABI
        # before advertising the Tree-sitter-only code_query tool.
        for language in ("python", "javascript", "typescript", "tsx"):
            self._language(language)

    def _language(self, language: str) -> Any:
        if language in self._languages:
            return self._languages[language]
        try:
            module = self._grammar_modules.get(language)
            if language == "python" and module is not None:
                capsule = module.language()
            elif language == "javascript" and module is not None:
                capsule = module.language()
            elif language == "typescript" and module is not None:
                capsule = module.language_typescript()
            elif language == "tsx" and module is not None:
                capsule = module.language_tsx()
            else:
                raise CodeIntelligenceError(f"unsupported Tree-sitter language: {language}")
        except (ImportError, AttributeError) as exc:
            raise CodeIntelligenceError(
                f"Tree-sitter grammar is unavailable for {language}; install the code-intel extra."
            ) from exc
        try:
            lang = self.Language(capsule)
        except Exception as exc:
            raise CodeIntelligenceError(
                f"Tree-sitter grammar for {language} is incompatible with the installed runtime: {exc}"
            ) from exc
        self._languages[language] = lang
        return lang

    def parse(self, language: str, source: bytes) -> tuple[Any, Any]:
        lang = self._language(language)
        try:
            parser = self.Parser(lang)
        except TypeError:
            parser = self.Parser()
            parser.language = lang
        tree = parser.parse(source)
        if tree is None:
            raise CodeIntelligenceError("Tree-sitter did not return a syntax tree")
        return lang, tree

    def query(self, language: str, source: bytes, query_text: str, *, start_line: int = 1, end_line: int | None = None) -> Iterator[dict[str, Any]]:
        lang, tree = self.parse(language, source)
        try:
            query = self.Query(lang, query_text)
            cursor = self.QueryCursor(query)
            if start_line != 1 or end_line is not None:
                cursor.set_point_range((start_line - 1, 0), (end_line if end_line is not None else source.count(b"\n") + 1, 0))
            captures = cursor.captures(tree.root_node)
            if getattr(cursor, "did_exceed_match_limit", False):
                raise CodeIntelligenceError("query match limit exceeded; narrow the line range or pattern")
        except Exception as exc:
            raise CodeIntelligenceError(f"invalid Tree-sitter query: {exc}") from exc
        if isinstance(captures, dict):
            # Deterministic pages without a second copy of all capture nodes.
            for nodes in captures.values():
                nodes.sort(key=lambda node: (node.start_byte, node.end_byte, node.type))
            items = ((name, node) for name in sorted(captures) for node in captures[name])
        else:  # compatibility with older Python bindings returning (node, capture-name)
            items = ((name, node) for node, name in captures)
        for capture, node in items:
            end = min(node.end_byte, node.start_byte + 2048)
            yield {
                "capture": str(capture), "node_type": str(node.type),
                "start_line": int(node.start_point[0]) + 1,
                "end_line": int(node.end_point[0]) + 1,
                "text": source[node.start_byte:end].decode("utf-8", errors="ignore"),
                "text_truncated": end < node.end_byte,
            }


_adapter_lock = threading.Lock()
_adapter_snapshot: tuple[_TreeSitterAdapter | None, str] | None = None


def _shared_adapter() -> tuple[_TreeSitterAdapter | None, str]:
    # Immutable grammar handles only; parsers/trees/cursors remain call-local.
    # Install/remove the optional extra requires a Crew restart.
    global _adapter_snapshot
    with _adapter_lock:
        if _adapter_snapshot is None:
            try:
                _adapter_snapshot = (_TreeSitterAdapter(), "")
            except (CodeIntelligenceError, ImportError, AttributeError, OSError) as exc:
                _adapter_snapshot = (None, str(exc))
        return _adapter_snapshot


def tree_sitter_runtime_available() -> bool:
    """Return True only when the core binding and all advertised grammars load."""
    return _shared_adapter()[0] is not None


class CodeIntelligenceEngine:
    MAX_SOURCE_BYTES = 2 * 1024 * 1024

    def __init__(self, sandbox: WorkspaceSandboxBackend) -> None:
        self.sandbox = sandbox
        self._ts, self._ts_error = _shared_adapter()

    @property
    def tree_sitter_available(self) -> bool:
        return self._ts is not None

    def status(self) -> dict[str, Any]:
        return {
            "tree_sitter_available": self.tree_sitter_available,
            "tree_sitter_error": self._ts_error or None,
            "languages": ["python", "javascript", "typescript", "tsx"] if self.tree_sitter_available else ["python"],
            "python_fallback": True,
        }

    @staticmethod
    def language_for(path: Path) -> str | None:
        return _LANGUAGE_BY_SUFFIX.get(path.suffix.lower())

    def _load(self, raw_path: str) -> tuple[Path, str, bytes]:
        path = self.sandbox.resolve_read_path(raw_path)
        if not path.is_file():
            raise CodeIntelligenceError(f"code intelligence target is not a file: {raw_path}")
        language = self.language_for(path)
        if language is None:
            raise CodeIntelligenceError(f"unsupported code file extension: {path.suffix or '<none>'}")
        try:
            size = path.stat().st_size
            if size > self.MAX_SOURCE_BYTES:
                raise CodeIntelligenceError(f"source file is too large for structural analysis ({size} bytes)")
            with path.open("rb") as handle:
                source = handle.read(min(size, self.MAX_SOURCE_BYTES) + 1)
            if len(source) != size:
                raise CodeIntelligenceError("source size changed during read; retry analysis")
        except OSError as exc:
            raise CodeIntelligenceError(f"cannot read source file: {exc}") from exc
        if len(source) > self.MAX_SOURCE_BYTES:
            raise CodeIntelligenceError("source file is too large for structural analysis")
        try:
            for bom, encoding in ((codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
                                  (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
                                  (codecs.BOM_UTF8, "utf-8-sig")):
                if source.startswith(bom):
                    break
            else:
                encoding = tokenize.detect_encoding(io.BytesIO(source).readline)[0] if language == "python" else "utf-8"
            text = source.decode(encoding)
            if "\x00" in text:
                raise CodeIntelligenceError("binary source is not supported")
            if encoding.lower().replace("_", "-") != "utf-8":
                source = text.encode("utf-8")
            if len(source) > self.MAX_SOURCE_BYTES:
                raise CodeIntelligenceError("normalized source is too large for structural analysis")
        except (UnicodeError, SyntaxError, LookupError) as exc:
            raise CodeIntelligenceError(f"unsupported source encoding: {exc}") from exc
        return path, language, source

    @staticmethod
    def _node_name(node: Any, source: bytes) -> str:
        try:
            name_node = node.child_by_field_name("name")
        except Exception:
            name_node = None
        if name_node is None:
            return ""
        return source[name_node.start_byte : name_node.end_byte].decode("utf-8", errors="replace")

    @classmethod
    def _ts_symbols(cls, language: str, source: bytes, root: Any, *, check: Callable[[], None] = lambda: None) -> Iterator[CodeSymbol]:
        mappings: dict[str, dict[str, str]] = {
            "python": {
                "class_definition": "class",
                "function_definition": "function",
            },
            "javascript": {
                "class_declaration": "class",
                "function_declaration": "function",
                "method_definition": "method",
            },
            "typescript": {
                "class_declaration": "class",
                "function_declaration": "function",
                "method_definition": "method",
                "interface_declaration": "interface",
                "type_alias_declaration": "type",
                "enum_declaration": "enum",
            },
            "tsx": {
                "class_declaration": "class",
                "function_declaration": "function",
                "method_definition": "method",
                "interface_declaration": "interface",
                "type_alias_declaration": "type",
                "enum_declaration": "enum",
            },
        }
        kinds = mappings.get(language, {})
        # Iterative DFS: retain only the active branch, not all symbols or siblings.
        stack = [(iter((root,)), "", "")]
        visited = 0
        while stack:
            visited += 1
            if visited % 128 == 0:
                check()
            nodes, parent, parent_kind = stack[-1]
            node = next(nodes, None)
            if node is None:
                stack.pop()
                continue
            kind = kinds.get(str(node.type))
            if language == "python" and kind == "function" and parent_kind == "class":
                kind = "method"
            if kind:
                name = cls._node_name(node, source)
                if name:
                    yield CodeSymbol(name, kind, int(node.start_point[0]) + 1,
                                     int(node.end_point[0]) + 1, parent, str(node.type))
                    parent = f"{parent}.{name}" if parent else name
                    parent_kind = kind
            stack.append((cls._named_children(node), parent, parent_kind))

    @staticmethod
    def _named_children(node: Any) -> Iterator[Any]:
        for i in range(node.named_child_count):
            child = node.named_child(i)
            if child is not None:
                yield child

    @staticmethod
    def _python_ast_symbols(source: bytes, *, check: Callable[[], None] = lambda: None) -> Iterator[CodeSymbol]:
        try:
            tree = ast.parse(source.decode("utf-8"))
        except (UnicodeDecodeError, SyntaxError, RecursionError) as exc:
            raise CodeIntelligenceError(f"Python AST fallback could not parse source: {exc}") from exc
        stack = [(iter((tree,)), "", "")]
        visited = 0
        while stack:
            visited += 1
            if visited % 128 == 0:
                check()
            nodes, parent, parent_kind = stack[-1]
            node = next(nodes, None)
            if node is None:
                stack.pop()
                continue
            kind = ""
            if isinstance(node, ast.ClassDef):
                kind = "class"
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = "method" if parent_kind == "class" else "function"
            if kind:
                name = node.name
                yield CodeSymbol(name, kind, node.lineno, node.end_lineno or node.lineno,
                                 parent, type(node).__name__)
                parent = f"{parent}.{name}" if parent else name
                parent_kind = kind
            stack.append((ast.iter_child_nodes(node), parent, parent_kind))

    @staticmethod
    def _overview(symbols: list[CodeSymbol]) -> str:
        if not symbols:
            return "(no class/function/type symbols found)"
        lines: list[str] = []
        for symbol in symbols:
            depth = symbol.parent.count(".") + (1 if symbol.parent else 0)
            indent = "  " * depth
            lines.append(
                f"{indent}- {symbol.kind} {symbol.name} [L{symbol.start_line}-L{symbol.end_line}]"
            )
        return "\n".join(lines)

    @staticmethod
    def _page(rows: Iterator[dict[str, Any]], *, offset: int, max_results: int,
              max_chars: int, check: Callable[[], None], overview: bool = False) -> tuple[list[dict[str, Any]], list[str], int | None]:
        limit = max(1, min(int(max_results), 1000))
        budget = max(2000, min(int(max_chars), 50000))
        offset = max(1, int(offset))
        out: list[dict[str, Any]] = []
        lines: list[str] = []
        used = 2
        try:
            for i, row in enumerate(rows, 1):
                check()
                if i < offset:
                    continue
                if len(out) >= limit:
                    return out, lines, i
                # A single very large identifier or capture cannot prevent pagination.
                for key in ("name", "parent", "capture", "text"):
                    value = row.get(key)
                    field_limit = 1024 if key == "text" else 256
                    if isinstance(value, str) and len(value) > field_limit:
                        row[key] = value[:field_limit]
                        row[key + "_truncated"] = True
                line = ""
                if overview:
                    depth = min(8, (row.get("parent") or "").count(".") + bool(row.get("parent")))
                    line = f'{"  " * depth}- {row["kind"]} {row["name"]} [L{row["start_line"]}-L{row["end_line"]}]'
                cost = len(json.dumps(row, ensure_ascii=False)) + 2 + len(line) + 1
                # Escaped control characters may occupy several JSON characters.
                # Shorten only an otherwise unreturnable first row; never drop it.
                while not out and used + cost > budget and isinstance(row.get("text"), str) and len(row["text"]) > 1:
                    row["text"] = row["text"][:len(row["text"]) // 2]
                    row["text_truncated"] = True
                    cost = len(json.dumps(row, ensure_ascii=False)) + 2 + len(line) + 1
                if used + cost > budget:
                    if not out:
                        raise CodeIntelligenceError("one structural result exceeds output budget; increase max_chars")
                    return out, lines, i
                used += cost
                out.append(row)
                if overview:
                    lines.append(line)
            return out, lines, None
        finally:
            rows.close()

    def symbols(self, raw_path: str, *, name: str = "", max_results: int = 200,
                offset: int = 1, max_chars: int = 16000, check: Callable[[], None] = lambda: None) -> dict[str, Any]:
        check()
        path, language, source = self._load(raw_path)
        check()
        backend = "python-ast-fallback"
        if self._ts is not None:
            try:
                _lang, tree = self._ts.parse(language, source)
                symbols = self._ts_symbols(language, source, tree.root_node, check=check)
                backend = "tree-sitter"
            except CodeIntelligenceError:
                if language != "python":
                    raise
                symbols = self._python_ast_symbols(source, check=check)
        elif language == "python":
            symbols = self._python_ast_symbols(source, check=check)
        else:
            raise CodeIntelligenceError(f"Tree-sitter is required for {language}; {self._ts_error or 'runtime unavailable'}")
        try:
            matcher = re.compile(name) if name else None
        except re.error as exc:
            raise CodeIntelligenceError(f"invalid symbol name regex: {exc}") from exc
        def rows():
            try:
                for symbol in symbols:
                    check()
                    if matcher is None or matcher.search(symbol.name) or matcher.search(f"{symbol.parent}.{symbol.name}".strip(".")):
                        yield symbol.as_dict()
            finally:
                symbols.close()
        page, lines, next_offset = self._page(rows(), offset=offset, max_results=max_results,
                                            max_chars=max_chars, check=check, overview=True)
        return {"path": self.sandbox.relative_display(path), "language": language, "backend": backend,
                "symbol_count": len(page), "overview": "\n".join(lines) or "(no class/function/type symbols found)",
                "symbols": page, "offset": offset, "next_offset": next_offset, "truncated": next_offset is not None}

    def query(self, raw_path: str, query_text: str, *, max_results: int = 200, offset: int = 1,
              max_chars: int = 16000, start_line: int = 1, end_line: int | None = None,
              check: Callable[[], None] = lambda: None) -> dict[str, Any]:
        check()
        if self._ts is None:
            raise CodeIntelligenceError("code_query requires Tree-sitter; Python AST fallback only supports code_symbols. " + (self._ts_error or ""))
        if end_line is not None and end_line < start_line:
            raise CodeIntelligenceError("end_line must be >= start_line")
        if len(query_text) > 8192:
            raise CodeIntelligenceError("Tree-sitter query exceeds 8192 characters")
        path, language, source = self._load(raw_path)
        check()
        if start_line > source.count(b"\n") + 1:
            raise CodeIntelligenceError("start_line is beyond end of file")
        rows = self._ts.query(language, source, query_text, start_line=start_line, end_line=end_line)
        page, _, next_offset = self._page(rows, offset=offset, max_results=max_results, max_chars=max_chars, check=check)
        return {"path": self.sandbox.relative_display(path), "language": language, "backend": "tree-sitter",
                "match_count": len(page), "matches": page, "offset": offset, "next_offset": next_offset,
                "truncated": next_offset is not None, "start_line": start_line, "end_line": end_line}

    def symbols_text(self, raw_path: str, *, name: str = "", max_results: int = 200) -> str:
        return json.dumps(self.symbols(raw_path, name=name, max_results=max_results), ensure_ascii=False, indent=2)

    def query_text(self, raw_path: str, query_text: str, *, max_results: int = 200) -> str:
        return json.dumps(self.query(raw_path, query_text, max_results=max_results), ensure_ascii=False, indent=2)
