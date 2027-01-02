"""A polling predicate never reads a conversation transcript on the event loop.

``ConversationLog.read_messages`` retries a failed open three times and pauses
between tries only OFF the loop (``_pause_for_transient_retry``): on the loop a
pause would block it, which is right for product code. A test that polls the
transcript from ``async_wait_until`` while a worker thread writes it therefore
spends all three tries inside the writer's window, and on Windows, where an
open can be denied while another handle is open, the read raises
``PermissionError`` and the test fails with nothing wrong in the code it tests.
``async_wait_until(..., off_loop=True)`` runs the predicate on a thread, where
the pause applies.

The scan finds each ``async_wait_until`` call of the tests whose predicate or
``describe`` reads a transcript without ``off_loop=True``. A read is a call of a
method named in ``READERS``, or of a function that makes one: a plain ``def`` in
the same file, or one the file imports from another test file, followed to any
depth.

It does not see a read reached through product code (a predicate that calls a
route which reads the transcript), through an attribute it cannot resolve
(``harness.rows()``), or a single read made on the loop outside a poll, which
races a writer only if the test left one running.
"""

from __future__ import annotations

import ast
import re
import sys
import weakref
from pathlib import Path

import pytest
from source_corpus import TEST_TREES, iter_statements, repo_root, texts_with

pytestmark = pytest.mark.xdist_group(name="tree_scan_test_transcript_poll_off_loop_guard")

#: The ``ConversationLog`` readers whose retry pauses only off the loop.
READERS = frozenset({"read_messages", "_read_messages"})
WAIT = "async_wait_until"
#: The arguments of ``async_wait_until`` that it evaluates where the poll runs.
EVALUATED = frozenset({"predicate", "describe"})
#: The module of an import in a file's text, where isort keeps one to a line.
IMPORTED = re.compile(r"^\s*(?:from|import)\s+([\w.]*\w)", re.MULTILINE)


def _called(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None


def _stem(dotted: str) -> str:
    """The name of the test file that an import of ``dotted`` may mean; empty for a module of
    the product or of the standard library."""
    package, _, rest = dotted.partition(".")
    if package in sys.stdlib_module_names or (package == "kiro_crew" and ".tests." not in rest):
        return ""
    return dotted.rpartition(".")[2]


class Scan:
    """The files that poll and the test files they import, to any depth: what each one imports,
    and the functions in it that read."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._last: tuple[Path, ast.Module | None] | None = None
        self._helpers: dict[Path, set[str]] = {}
        self._imported: dict[Path, tuple[dict[str, tuple[str, str]], dict[str, str]]] = {}
        self._modules: dict[Path, set[str]] = {}
        self._named: dict[str, list[Path]] = {"": []}
        #: The files that name a reader, or import one that does. No other is parsed.
        self.reading: set[Path] = set()

        polls = wave = self._tests_with(WAIT)
        while new := {_stem(m) for path in wave for m in self._modules[path]} - self._named.keys():
            self._named.update((stem, []) for stem in new)
            wave = self._tests_with("def", tuple(f"/{stem}.py" for stem in sorted(new)))
            for path in wave:
                self._named[path.stem].append(path)
        while more := {
            path
            for path, modules in self._modules.items()
            if path not in self.reading and any(self.module(m) in self.reading for m in modules)
        }:
            self.reading |= more
        self.files = [path for path in polls if path in self.reading]

    def _tests_with(self, word: str, ending: str | tuple[str, ...] = ".py") -> list[Path]:
        """The test files that hold ``word``, with a note of what each imports and if it reads."""
        under = TEST_TREES if self.root == repo_root() else self.root
        paths = []
        for path, text in texts_with(word, under=under, suffix=ending):
            paths.append(path)
            self._modules[path] = set(IMPORTED.findall(text))
            if any(reader in text for reader in READERS):
                self.reading.add(path)
        return paths

    def module(self, dotted: str) -> Path | None:
        """The test file that an import of ``dotted`` names: a folder on ``sys.path`` is not
        known here, so the one file of that name. A name two files share means neither."""
        found = self._named.get(_stem(dotted), [])
        return found[0] if len(found) == 1 else None

    def tree(self, path: Path) -> ast.Module | None:
        """The module at ``path``. Only the last one is kept: the trees of all of them would
        stay in the worker's memory, and few are parsed twice."""
        if self._last is None or self._last[0] != path:
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, SyntaxError, ValueError):
                tree = None
            self._last = (path, tree)
        return self._last[1]

    def _imports(self, path: Path) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
        """``({local name: (module, its name there)}, {local alias: module})``."""
        if path in self._imported:
            return self._imported[path]
        names: dict[str, tuple[str, str]] = {}
        aliases: dict[str, str] = {}
        tree = self.tree(path)
        for node in iter_statements(tree) if tree is not None else ():
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    names[alias.asname or alias.name] = (node.module, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    aliases[alias.asname or alias.name.rsplit(".", 1)[-1]] = alias.name
        self._imported[path] = (names, aliases)
        return names, aliases

    def helpers(self, path: Path | None) -> set[str]:
        """The plain functions of ``path`` that read a transcript, directly or through a call."""
        if path not in self.reading:
            return set()
        if path in self._helpers:
            return self._helpers[path]
        found = self._helpers[path] = set()  # set before the walk: an import cycle ends here
        tree = self.tree(path)
        statements = iter_statements(tree) if tree is not None else ()
        functions = [n for n in statements if isinstance(n, ast.FunctionDef)]
        grew = True
        while grew:
            grew = False
            for function in functions:
                if function.name not in found and self.reads(path, function):
                    found.add(function.name)
                    grew = True
        return found

    def reads(self, path: Path, node: ast.AST) -> bool:
        """Whether ``node``, in ``path``, names or calls something that reads a transcript."""
        names, aliases = self._imports(path)
        local = self._helpers.get(path, set())

        def named(name: str) -> bool:
            if name in local:
                return True
            return name in names and names[name][1] in self.helpers(self.module(names[name][0]))

        if isinstance(node, ast.Name):
            return named(node.id)
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call):
                continue
            func, name = inner.func, _called(inner)
            if name in READERS:
                return True
            if isinstance(func, ast.Name) and named(func.id):
                return True
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                owner = func.value.id
                if owner in aliases and func.attr in self.helpers(self.module(aliases[owner])):
                    return True
                if owner in ("self", "cls") and func.attr in local:
                    return True
        return False

    def on_loop_polls(self, path: Path) -> list[int]:
        """Lines of ``async_wait_until`` calls in ``path`` that read a transcript on the loop."""
        tree = self.tree(path)
        if tree is None:
            return []
        self.helpers(path)
        lines = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _called(node) != WAIT:
                continue
            off_loop = any(
                keyword.arg == "off_loop"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in node.keywords
            )
            evaluated = node.args[:1] + [k.value for k in node.keywords if k.arg in EVALUATED]
            if not off_loop and any(self.reads(path, part) for part in evaluated):
                lines.append(node.lineno)
        return lines

    def offenders(self) -> list[str]:
        found = []
        for path in self.files:
            rel = path.relative_to(self.root).as_posix()
            found.extend(f"{rel}:{line}" for line in self.on_loop_polls(path))
        return found


def test_no_polling_predicate_reads_a_transcript_on_the_event_loop() -> None:
    scan = Scan(repo_root())
    # The scan is alive: it parses this tree and finds the polls that read off the loop.
    reading = [p for p in scan.files if p.name == "test_taskrunner_coverage.py"]
    assert reading and "_transcript" in scan.helpers(reading[0])
    offenders = scan.offenders()
    assert not offenders, (
        "these async_wait_until calls read a conversation transcript on the event loop; "
        "pass off_loop=True so the read's retry can pause (see this module's docstring):\n  "
        + "\n  ".join(offenders)
    )


# `twice` comes first: it reads only through `rows`, which the scan meets after it.
HELPERS = (
    "def twice(log):\n"
    "    return rows(log) + rows(log)\n"
    "def rows(log):\n"
    "    return log.read_messages('k')\n"
    "def unrelated(log):\n"
    "    return log.name\n"
    "async def waits(log):\n"
    "    return log.read_messages('k')\n"
)

# Each case: the lines of a coroutine's body, and whether its poll reads on the loop.
CASES: dict[str, tuple[str, bool]] = {
    "a reader in the predicate": (
        "await async_wait_until(lambda: len(log.read_messages('k')) > 1)",
        True,
    ),
    "the private reader": ("await async_wait_until(lambda: log._read_messages('k'))", True),
    "a reader in describe only": (
        "await async_wait_until(lambda: done, describe=lambda: log.read_messages('k'))",
        True,
    ),
    "the predicate by keyword": (
        "await async_wait_until(predicate=lambda: log.read_messages('k'))",
        True,
    ),
    "a helper of the same file": ("await async_wait_until(lambda: local_rows(log))", True),
    "a helper passed by name": ("await async_wait_until(local_reads)", True),
    "an imported helper": ("await async_wait_until(lambda: rows(log))", True),
    "an imported helper that calls one": ("await async_wait_until(lambda: twice(log))", True),
    "a helper through a module alias": ("await async_wait_until(lambda: shared.rows(log))", True),
    "a qualified wait": ("await wait.async_wait_until(lambda: log.read_messages('k'))", True),
    "off_loop=False": (
        "await async_wait_until(lambda: log.read_messages('k'), off_loop=False)",
        True,
    ),
    "off_loop=True": (
        "await async_wait_until(lambda: log.read_messages('k'), off_loop=True)",
        False,
    ),
    "off_loop=True on a helper": (
        "await async_wait_until(lambda: twice(log), describe=lambda: rows(log), off_loop=True)",
        False,
    ),
    "no reader": ("await async_wait_until(lambda: seen, describe=lambda: seen)", False),
    "an imported function that reads nothing": (
        "await async_wait_until(lambda: unrelated(log))",
        False,
    ),
    "a reader in another argument": (
        "await async_wait_until(lambda: seen, timeout=len(log.read_messages('k')))",
        False,
    ),
    "a read beside the poll": (
        "before = log.read_messages('k')\n    await async_wait_until(lambda: seen)",
        False,
    ),
    "another wait helper": ("await wait_for(lambda: log.read_messages('k'))", False),
}


@pytest.mark.parametrize("name", CASES)
def test_the_scan_finds_a_poll_that_reads_on_the_loop_and_no_other(
    tmp_path: Path, name: str
) -> None:
    body, on_loop = CASES[name]
    tests = tmp_path / "test"
    tests.mkdir()
    (tests / "shared.py").write_text(HELPERS, encoding="utf-8")
    source = (
        "import shared\n"
        "from shared import rows, twice, unrelated\n"
        "from kiro_crew.testing import wait\n"
        "from kiro_crew.testing.wait import async_wait_until\n"
        "def local_rows(log):\n"
        "    return log.read_messages('k')\n"
        "def local_reads():\n"
        "    return local_rows(LOG)\n"
        f"async def test_it(log):\n    {body}\n"
    )
    (tests / "test_case.py").write_text(source, encoding="utf-8")
    scan = Scan(tmp_path)
    assert scan.helpers(tests / "shared.py") == {"rows", "twice"}
    if not on_loop:
        assert scan.offenders() == []
        return
    line = source.count("\n", 0, source.index("async_wait_until(", source.index("async def"))) + 1
    assert scan.offenders() == [f"test/test_case.py:{line}"]


def test_the_scan_follows_imports_to_any_depth_and_ends_on_a_cycle(tmp_path: Path) -> None:
    tests = tmp_path / "src" / "pkg" / "tests"
    tests.mkdir(parents=True)
    (tests / "deep.py").write_text(HELPERS, encoding="utf-8")
    (tests / "middle.py").write_text(
        "from deep import rows\nfrom top import again\ndef through(log):\n    return rows(log)\n",
        encoding="utf-8",
    )
    (tests / "top.py").write_text(
        "from middle import through\ndef again(log):\n    return through(log)\n", encoding="utf-8"
    )
    (tests / "test_deep.py").write_text(
        "from top import again\nasync def test_it(log):\n"
        "    await async_wait_until(lambda: again(log))\n",
        encoding="utf-8",
    )
    # A helper method the poll reaches through `self`.
    (tests / "test_method.py").write_text(
        "class TestBox:\n"
        "    def boxed(self, log):\n        return log.read_messages('k')\n"
        "    def plain(self, log):\n        return log.name\n"
        "    async def test_reads(self, log):\n"
        "        await async_wait_until(lambda: self.boxed(log))\n"
        "    async def test_does_not(self, log):\n"
        "        await async_wait_until(lambda: self.plain(log))\n",
        encoding="utf-8",
    )
    # A file that does not parse, and a stem two modules share, are passed over.
    (tests / "test_broken.py").write_text("async_wait_until(\n", encoding="utf-8")
    other = tmp_path / "test"
    other.mkdir()
    (other / "deep.py").write_text("def rows(log):\n    return []\n", encoding="utf-8")
    scan = Scan(tmp_path)
    assert scan.module("deep") is None and scan.helpers(tests / "top.py") == set()
    assert scan.offenders() == ["src/pkg/tests/test_method.py:7"]
    (other / "deep.py").unlink()
    assert Scan(tmp_path).offenders() == [
        "src/pkg/tests/test_deep.py:3",
        "src/pkg/tests/test_method.py:7",
    ]


def test_the_scan_keeps_one_tree_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = "async def test_it():\n    await async_wait_until(f)\n"
    tests = tmp_path / "test"
    tests.mkdir()
    for number in range(9):
        (tests / f"test_{number}.py").write_text(f"{source}# read_messages\n", encoding="utf-8")
    (tests / "test_reads_nothing.py").write_text(source, encoding="utf-8")  # is not parsed
    parse, trees, alive = ast.parse, weakref.WeakSet(), []

    def parsed(source: str) -> ast.Module:
        trees.add(tree := parse(source))
        alive.append(len(trees))
        return tree

    with monkeypatch.context() as patched:  # pytest parses too, for the report of a failure
        patched.setattr(ast, "parse", parsed)
        assert Scan(tmp_path).offenders() == []
    assert alive == [1] + [2] * 8  # the one before is let go once the next is there
