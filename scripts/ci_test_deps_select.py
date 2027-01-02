"""Find the tests a diff can affect, from the record of what each test uses.

`scripts/ci_test_map.py select` asks it on the command line. The record
(`scripts/ci_test_deps_bundle.py`) says, for the commit it was made at, which functions
each test ran, which files it read, and what the statements of each module used when it
was imported. A test is selected when the diff can reach it:

* **a changed or removed function**: the tests that ran it. A module whose body
  ran it when it was imported bound names with the result; those count as changed. So does
  its name when its signature is another: a call that Python refused never ran it.
* **a changed name**: a constant, a class statement, a class attribute or its place in
  the class, a default, a decorator or a docstring. Every function that uses the name
  counts as changed, and every name defined with it too, and so on. Names are followed
  the way Python binds them (`references`). Code that takes an attribute off an object
  without naming the class counts for the tests that used the class as well, and a new
  method that an operator calls for whoever uses the class.
* **another statement of a module's body** (an `if`, a call, an assignment to a thing that
  the module did not make): everything in the file, and whoever imports it, be it through
  other modules. That of a package runs before each module in it.
* **an import** that a module did not have, or of something that is gone: it can fail, so
  a few tests that import the module run, if no other does.
* **a changed, added or removed file**: the tests that read it. For one that comes or
  goes, also those that listed its directory or asked whether it is there. A test that
  asked which files hold certain words is selected when this one holds them, before the
  change or after it, and otherwise did not see it. The same goes for a module that did
  one of these when imported. A folder counts as a file when it comes or goes. What a
  program other than Python and git reads is not seen: a test that starts one runs when
  any file in the same top-level directory changes.
* **a name, its value or a signature that comes, goes or changes**: the tests that look at
  what the modules they import are made of, with `vars` or `inspect.signature` for
  example (`ci_test_deps_facts.LOOKS`).
* **an edited test file**: all its tests.

`Search` follows these until nothing new turns up. What every test runs before its
own code, the autouse fixtures of the conftests, is kept apart in the record: a
change there, or a fixture that becomes one of them, selects the tests that use a
module the fixture looks after, or every test below when it names none.

Not followed: a changed default of a field that a test sees only through what
`dataclass` writes for it, such as `==`; and what the import of an unchanged module does
to others, when the diff is what has a test import it.

Selected whatever the diff is: every test of a file with one that failed when it was
recorded by itself, because it may need what an earlier one leaves; a test that reads
the history or state of the checkout through git; and one that started a Python the
recorder could not see into. A test that was skipped where the record was made runs
when others of its file do.

The record is at most a few days older than the diff's base, and is not asked about what
`main` wrote in between (`Since`). A test written or changed since runs. A function that
names a changed one runs it, if the function was written or changed since. So does one
that names a changed file or a folder above it. And a test that ran a function which
names a changed one may take another way through it now, if `main` changed something
else that the test used. That is as far as it goes: a test that `main` sent to functions
it did not run before is not followed through them.

`everything` in the result gives the reason to run the whole suite: the diff changes
how tests are run (`HARNESS`) or the mode of a file, the record cannot answer, or time
ran out.

Standard library only: CI runs this with the system interpreter.
"""

from __future__ import annotations

import ast
import builtins
import fnmatch
import functools
import itertools
import re
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_test_deps_bundle as bundle  # noqa: E402  (path set immediately above)
import ci_test_deps_facts as code  # noqa: E402
import git_names  # noqa: E402

#: Files that change how every test is run.
HARNESS = re.compile(
    r"setup\.cfg|pyproject\.toml|conftest\.py|\.github/workflows/ci\.yml"
    r"|\.github/actions/(run-as-runner|seed-python-tool-cache|setup-windows-tests)/.*"
    r"|scripts/ci_(fork_runner|file_shards|pytest_progress|faulthandler_budget|main_red_skip"
    r"|shard_retry\w*|test_deps_\w+|test_selection\w*)\.py|scripts/git_names\.py"
    r"|scripts/ci/coverage_core\.py"
)
TEST_FILE = re.compile(r"(.*/)?(test_[^/]*|[^/]*_test)\.py")
#: What decides which tests of a file are collected, or skips all of them.
COLLECTS = re.compile(r"pytestmark|importorskip|allow_module_level|__test__|collect_ignore")
#: A name that says nothing about who uses a module.
UNFOLLOWED = "__all__"
DOCSTRING = "__doc__"
#: A function that the import of this many modules runs reaches the whole suite.
MAX_IMPORT_USERS = 3000
#: How many test files try an import, or a fixture, that can fail.
TRIALS = 3
TIMEOUT_SECONDS = 60.0
GIT_SECONDS = 60
#: What git calls the mode of a folder.
FOLDER_MODE = "040000"
#: A word or a path at the beginning of a string, or after a `/` in it.
_IN_QUOTES = re.compile(r"""(?<=["'/])[^\s"'/]+(?:/[^\s"'/]+)*""")
_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

#: What a function uses that does one thing on Windows and another elsewhere.
ON_WINDOWS = (".win32", ".win", ".nt", ".Windows", "IS_WINDOWS", ".IS_WINDOWS")

FUNCTION, NAME = "function", "name"
Item = tuple[str, str, str]


class Everything(Exception):
    """The whole suite must run; the message says why."""


class Change(NamedTuple):
    """One file of a diff; *old* or *new* is empty when it was added or removed.

    A folder is one too when it comes with its first file, or goes with its last.
    """

    old: str
    new: str
    folder: bool = False

    @property
    def paths(self) -> set[str]:
        return {self.old, self.new} - {""}

    @property
    def moved(self) -> bool:
        return self.old != self.new


class Written(NamedTuple):
    """What a diff writes into one file."""

    #: The lines it did not have, by number. Where lines are gone it is the two around them,
    #: with None for a text.
    lines: dict[int, str | None]
    removed: list[str]


class Selected(NamedTuple):
    """The tests to run, or the reason to run everything."""

    #: Test file -> the tests of it that the record knows, as bits. Run a file also for the
    #: tests in it that the record does not know; no bit is set when it is here only for those.
    tests: dict[str, int]
    everything: str | None = None


class Repository:
    """Reads commits of the clone at *root*."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def git(self, *args: str, data: bytes = b"") -> bytes:
        done = subprocess.run(
            git_names.git_argv(*args),
            cwd=self.root,
            input=data,
            check=True,
            capture_output=True,
            timeout=GIT_SECONDS,
            env=git_names.git_env(),
        )
        return done.stdout

    def commit(self, name: str) -> str:
        return self.git("rev-parse", "--verify", f"{name}^{{commit}}").decode().strip()

    def changes(self, old: str, new: str) -> list[Change]:
        """What differs between two commits. A renamed file was removed and added."""
        listed = self.git("diff-tree", "-r", "-t", "--raw", "--no-renames", "-z", old, new)
        parts = iter(listed.decode("utf-8", "surrogateescape").split("\0"))
        found = []
        for entry, path in zip(parts, parts):
            before, after, _, _, status = entry.lstrip(":").split(" ")
            folder = FOLDER_MODE in (before, after)
            if status in "AD":
                found.append(
                    Change("" if status == "A" else path, "" if status == "D" else path, folder)
                )
            elif before != after:
                raise Everything(f"{git_names.shown(path)} changes its mode")
            elif not folder:
                found.append(Change(path, path))
        return found

    def written(self, old: str, new: str) -> dict[str, Written]:
        """What a diff writes into each Python file."""
        out = self.git("diff", "-U0", "--no-renames", old, new, "--", ":(glob)**/*.py")
        found: dict[str, Written] = {}
        lines, removed = Written({}, [])
        rest = iter(out.decode("utf-8", "replace").split("\n"))
        for line in rest:
            hunk = _HUNK.match(line)
            if line.startswith("+++ "):
                path = git_names.header_path(line) or ""
                lines, removed = found.setdefault(path, Written({}, []))
            elif hunk:
                gone, first, count = (int(n or 1) for n in hunk.groups())
                if not count:
                    lines |= {first: None, first + 1: None}
                while gone or count:
                    line = next(rest)
                    if line[:1] == "-":
                        removed.append(line[1:])
                        gone -= 1
                    elif line[:1] == "+":
                        lines[first] = line[1:]
                        first, count = first + 1, count - 1
        return found

    def fetch(self, old: str, new: str) -> None:
        """Get the files that differ. CI's clone fetches the text of an old version when it is
        asked for: a diff asks for all of them in one request, `cat-file` would for each."""
        self.git("diff", "--shortstat", "--no-renames", old, new)

    def texts(self, commit: str, paths: Iterable[str]) -> dict[str, str]:
        """The text of each of *paths* at *commit*; one that is not there is left out."""
        wanted = list(paths)
        if any("\n" in path for path in wanted):
            raise Everything("the name of a file has a line break")
        names = "".join(f"{commit}:{path}\n" for path in wanted)
        out = self.git("cat-file", "--batch", data=names.encode("utf-8", "surrogateescape"))
        found, place = {}, 0
        for path in wanted:
            end = out.index(b"\n", place)
            header = out[place:end].split(b" ")
            place = end + 1
            if header[-1] != b"missing":
                size = int(header[-1])
                found[path] = out[place : place + size].decode("utf-8", "replace")
                place += size + 1
        return found

    def naming(self, commit: str, words: Iterable[str], *files: str) -> list[str]:
        """Those of *files* (git pathspecs) that hold one of *words*, a whole word, at *commit*."""
        search = ("grep", "-l", "-z", "-w", "-F", "-f", "-", commit, "--", *files)
        try:
            found = self.git(*search, data="\n".join(words).encode())
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:  # 1: no file does
                raise
            return []
        names = found.decode("utf-8", "surrogateescape").split("\0")
        return [name.partition(":")[2] for name in names if name]


def module_names(path: str) -> tuple[str, ...]:
    """The names a file is imported by. One outside `src/` can be found by its stem alone."""
    name = code.module_name(path)
    return (name,) if path.startswith("src/") else (name, name.rpartition(".")[2])


def reached_through(path: str) -> Iterator[tuple[str, str]]:
    """The modules that give access to what a file defines: itself, then the packages it is
    in. With each package comes the name in it that leads to the file."""
    for name in module_names(path):
        yield name, ""
    name = code.module_name(path)
    while "." in name:
        name, _, below = name.rpartition(".")
        yield name, below


def digests_differ(old: Mapping[str, str], new: Mapping[str, str]) -> set[str]:
    """Names of *old* that are gone or differ in *new*."""
    return {name for name, digest in old.items() if new.get(name) != digest}


def differing(old: Mapping[str, str], new: Mapping[str, str]) -> set[str]:
    """Names that only one of them has, or that differ."""
    return digests_differ(old, new) | digests_differ(new, old)


def reordered(old: code.Facts, new: code.Facts) -> set[str]:
    """Attributes that their class lists at another place among those it had and still has."""
    found: set[str] = set()
    now = code.attributes(new)
    for cls, names in code.attributes(old).items():
        kept = [name for name in names if name in new.symbols]
        order = [name for name in now.get(cls, ()) if name in old.symbols]
        found.update(a for a, b in zip(kept, order) if a != b)
    return found


def parsed(text: str | None) -> code.Facts | None:
    """The facts of a source; None when it is not Python of this interpreter's version."""
    if text is None:
        return None
    try:
        return code.read(text)
    except (SyntaxError, ValueError, RecursionError):
        return None


NOTHING = code.Facts({}, {}, {}, {}, {}, [], {}, [], [], set())


class Since:
    """The files `main` changed after the record was made, as they are at the base.

    Answers what `ci_test_deps_bundle.Record` answers about names, for these files. A
    file is parsed when someone first asks about a word in it (`read`).
    """

    def __init__(self, record: bundle.Record, repository: Repository, base: str) -> None:
        self.record = record
        changes = repository.changes(record.meta["commit"], base)
        self.files = {path for c in changes if not c.folder for path in c.paths}
        #: The files and folders among them that the record does not know.
        self.added = {c.new for c in changes if not c.old}
        #: What main wrote since into each Python file.
        self.written = repository.written(record.meta["commit"], base)
        self.texts = repository.texts(base, [c.new for c in changes if c.new.endswith(".py")])
        self._facts: dict[str, code.Facts] = {}
        self._rewritten: dict[str, set[Item]] = {}
        self._words: dict[str, list[str]] = defaultdict(list)
        for path, text in self.texts.items():
            for word in set(re.findall(r"\w+", text)):
                self._words[word].append(path)
        self.modules = record.modules | {code.module_name(path) for path in self.texts}
        self._tables: dict[str, bundle.Table] = {}
        self._using: dict[str, list[str]] = defaultdict(list)
        self._imports: dict[str, dict[str, list[tuple[str, int]]]] = {}

    def read(self, word: str) -> None:
        for path in self._words.pop(word, ()):
            if path in self._tables:
                continue
            facts = self.facts(path)
            units = bundle.units(facts)
            self._tables[path] = bundle.Table(units, self.record)
            for name in units["uses"]:
                self._using[name].append(path)
            for (module, name), found in bundle.imported(facts, path).items():
                rows = self._imports.setdefault(module, {}).setdefault(name, [])
                rows += [(path, unit) for unit in found]

    def facts(self, path: str) -> code.Facts:
        if path not in self._facts:
            self._facts[path] = parsed(self.texts.get(path)) or NOTHING
        return self._facts[path]

    def at(self, path: str, line: int) -> set[Item]:
        """The function that holds a line of a file, or else the names its statement binds."""
        facts = self.facts(path)
        function = code.function_at(facts.lines, line)
        if function:
            return {(FUNCTION, path, function)}
        return {(NAME, path, name) for name in code.bound_at(facts.statements, line) or ()}

    def rewritten(self, path: str) -> set[Item]:
        """What main wrote or changed in a file."""
        if path not in self._rewritten:
            lines = self.written[path].lines if path in self.written else ()
            self._rewritten[path] = set().union(*(self.at(path, line) for line in lines))
        return self._rewritten[path]

    def changed(self, path: str) -> tuple[set[str], set[str]]:
        """The functions of a file that main wrote or changed, and those that use something else
        in it that main did, such as a table of cases, or belong to a class that does. All of
        them when that decides which tests the file has. And what else it is, by name."""
        lines, removed = self.written[path]
        functions = code.function_lines(self.texts.get(path, ""))
        held = {line: code.function_at(functions, line) for line in lines}
        names = {name for name in held.values() if name}
        outside = [
            text
            for line, text in lines.items()
            if held[line] is None and (text is None or text.strip() and text.lstrip()[0] != "#")
        ]
        if not outside:
            return names, set()
        facts = self.facts(path)
        used = code.reached(facts, {name for *_, name in self.rewritten(path)})
        if "pytestmark" in used or any(COLLECTS.search(text or "") for text in outside + removed):
            return names | set(facts.functions), used
        classes = tuple(f"{name.removesuffix('.pytestmark')}." for name in used)
        names |= {name for name in facts.functions if name.startswith(classes)}
        return names | code.users(facts, used), used

    def tests(self) -> Iterator[tuple[str, set[str]]]:
        """Each test file that the record knows, with what main changed of it."""
        for path in self.written.keys() & self.record.summary.keys():
            names, _ = self.changed(path)
            if names:
                yield path, names

    @functools.cached_property
    def met(self) -> bundle.TestSet:
        """The tests that used something main changed: they may go another way now."""
        found: bundle.TestSet = {}
        names: set[Item] = set()
        for path in self.files:
            table = self.record.table(path)
            functions, others = self.changed(path) if path in self.written else (set(), ())
            names |= {(NAME, path, name) for name in others if name != UNFOLLOWED}
            if table:
                join(found, table.readers())
                join(found, table.ran("own", functions))
        join(found, runners(self.record, users(self.record, names)))
        return found

    def naming(self, paths: Collection[str]) -> Iterator[Item]:
        """What main wrote or changed that names one of *paths* or a folder above it: it may
        have begun to read the file, or to look through the folder."""
        names = {path.rpartition("/")[2] for path in paths}
        known = names.union(*(_runs(path) for path in paths))

        def named(text: str, in_a_path: bool) -> bool:
            name = text.strip("/")
            if name in known:  # one word by itself can mean anything
                return in_a_path or "." in name or "/" in text.lstrip("/")
            pattern = name.rpartition("/")[2] if in_a_path and "*" in name else ""
            return bool(pattern) and any(fnmatch.fnmatchcase(name, pattern) for name in names)

        for path in self.written:
            text = self.texts.get(path, "")
            if not any(word in known or "*" in word for word in set(_IN_QUOTES.findall(text))):
                continue
            for line, string, in_a_path in code.path_strings(text):
                if named(string, in_a_path):
                    yield from self.at(path, line) & self.rewritten(path)

    def table(self, path: str) -> bundle.Table | None:
        return self._tables.get(path)

    def using(self, name: str) -> Iterable[str]:
        return self._using.get(name, ())

    def importing(self, module: str, name: str) -> Iterable[tuple[str, int]]:
        return self._imports.get(module, {}).get(name, ())

    def importers(self, module: str) -> set[str]:
        return {file for rows in self._imports.get(module, {}).values() for file, _ in rows}


def join(tests: bundle.TestSet, more: Mapping[int, int]) -> None:
    """Add *more* to *tests*."""
    for test, bits in more.items():
        if bits:
            tests[test] = tests.get(test, 0) | bits


def _runs(path: str) -> Iterator[str]:
    """What can stand for a path or a folder above it: each run of its parts."""
    parts = path.split("/")
    for first in range(len(parts)):
        yield from itertools.accumulate(parts[first:], "{}/{}".format)


def references(index: bundle.Record | Since, path: str, name: str) -> Iterator[Item]:
    """The functions and names that refer to what *path* defines as *name*.

    The file itself uses it as a variable. Another one imports the name, or uses it as an
    attribute of the module, which it must import for that. An attribute of a class counts
    in every file that imports something from the module. What a module defines can also
    be had from a package above it: a file that imports only the package must name the
    way down, and a module of the package goes before another thing of that name.
    """
    top, _, attribute = name.partition(".")
    last = name.rpartition(".")[2]
    seeing = {path}
    for module, below in reached_through(path):
        if below and f"{module}.{top}" in index.modules:
            continue
        whole = {file for file, _ in index.importing(module, "")}
        seeing |= whole.intersection(index.using("." + below)) if whole and below else whole
        if attribute:
            seeing.update(file for file, _ in index.importing(module, top))
            seeing |= set() if below else index.importers(module)
            continue
        for file, unit in index.importing(module, top):
            yield item(index, file, unit)
        for file, _ in index.importing(module, "*"):
            yield NAME, file, top
    for file in index.using("." + last):
        if file in seeing:
            yield from units_using(index, file, "." + last)
    if not (attribute and last == DOCSTRING):  # the bare name is the module's
        yield from units_using(index, path, last)


def users(record: bundle.Record, names: Iterable[Item]) -> dict[str, set[str]]:
    """File -> the functions in it that use one of *names*, or a name made with one."""
    found: dict[str, set[str]] = defaultdict(set)
    seen = todo = set(names)
    while todo:
        using = {item for _, path, name in todo for item in references(record, path, name)}
        for kind, path, unit in using:
            if kind == FUNCTION:
                found[path].add(unit)
        todo = {item for item in using if item[0] == NAME} - seen
        seen = seen | todo
    return found


def runners(record: bundle.Record, functions: Mapping[str, set[str]]) -> bundle.TestSet:
    """The tests that ran one of *functions*, by file, themselves."""
    tests: bundle.TestSet = {}
    for path, names in functions.items():
        table = record.table(path)
        join(tests, table.ran("own", names) if table else {})
    return tests


def item(index: bundle.Record | Since, file: str, position: int) -> Item:
    table = index.table(file)
    assert table is not None
    is_function, unit = table.unit(position)
    return FUNCTION if is_function else NAME, file, unit


def units_using(index: bundle.Record | Since, file: str, name: str) -> Iterator[Item]:
    table = index.table(file)
    for is_function, unit in table.using(name) if table else ():
        yield FUNCTION if is_function else NAME, file, unit


class Search:
    """Follows a diff through the record."""

    def __init__(
        self, record: bundle.Record, repository: Repository, base: str, head: str, seconds: float
    ) -> None:
        self.record = record
        self.end = time.monotonic() + seconds
        self.changes = repository.changes(base, head)
        for path in sorted(path for change in self.changes for path in change.paths):
            if HARNESS.fullmatch(path):
                raise Everything(f"{git_names.shown(path)} changes how tests are run")
        texts = {".py"}.union(*(question.suffixes for question, *_ in record.questions))
        read = [c for c in self.changes if (c.new or c.old).endswith(tuple(texts))]
        repository.fetch(base, head)
        self.old = repository.texts(base, [c.old for c in read if c.old])
        self.new = repository.texts(head, [c.new for c in read if c.new])
        self.since = Since(record, repository, base)
        self.repository = repository
        self.base = base
        self.head = head
        #: Every function and name found to be changed, and what led to it.
        self.found: dict[Item, Item | None] = {}
        self._work: list[Item] = []
        self._source: Item | None = None
        self._touching: dict[str, bundle.TestSet] = {}
        self._protected: dict[tuple[str, str], frozenset[str] | None] = {}
        self._using_class: dict[tuple[str, str], bundle.TestSet] = {}
        self._branching: dict[str, frozenset[str]] = {}
        self._on_windows: set[str] = set()
        #: Names that modules of the product no longer have.
        self._gone: set[str] = set()
        #: The files with an import that can fail since the diff.
        self._trying: set[str] = set()
        #: The test files that the diff removes.
        self._deleted = {
            record.index[change.old]
            for change in self.changes
            if not change.new and change.old in record.summary
        }
        #: The tests that a changed fixture or hook runs for, and what led to it.
        self._guarded: list[tuple[bundle.TestSet, Any]] = []
        self._modules = {
            name: path
            for path in reversed(record.paths)
            if path.startswith("src/")
            for name in module_names(path)
        }
        self.skipped = record.skipped()
        self.tests: bundle.TestSet = {}
        #: Why tests were added: the reason, the change or item behind it, and the tests.
        self.added: list[tuple[str, Any, Mapping[int, int]]] = []

    # -- collecting tests -------------------------------------------------------------

    def add(self, tests: Mapping[int, int], why: str, behind: Any = None) -> None:
        if tests:
            self.added.append((why, behind or self._source, tests))
        join(self.tests, tests)

    def whole(self, files: Iterable[str]) -> bundle.TestSet:
        """All tests of these test files."""
        return {self.record.index[file]: self.record.every_test(file) for file in files}

    def add_file(self, path: str, why: str) -> None:
        """All tests of a test file."""
        bits = self.record.every_test(path)
        if bits:
            self.add({self.record.index[path]: bits}, why)

    def add_guarded(
        self, tests: bundle.TestSet, modules: Iterable[str] | None, behind: Any = None
    ) -> None:
        """Those of *tests* that use one of *modules*; None: all of them."""
        if modules is None:
            self.add(tests, "every test runs it", behind)
            return
        self._guarded.append((tests, behind))
        for module in modules:
            using = self.touching(module)
            both = {test: bits & using[test] for test, bits in tests.items() if test in using}
            self.add(both, f"every test runs it, and these use {module}", behind)

    def touching(self, path: str) -> bundle.TestSet:
        """The tests that ran something in *path* themselves, or whose file imports it."""
        if path not in self._touching:
            table = self.record.table(path)
            found = table.ran("own") if table else {}
            for module in module_names(path):
                for file in self.record.importers(module) & self.record.summary.keys():
                    found[self.record.index[file]] = self.record.every_test(file)
            self._touching[path] = found
        return self._touching[path]

    def why(self, test: str) -> Iterator[str]:
        """What selected `file::test`, a line each, and the way back to the diff."""
        path, _, name = test.partition("::")
        ids = self.record.ids(path)[0]
        bit, number = 1 << ids.index(name), self.record.index[path]
        for reason, behind, tests in self.added:
            if not tests.get(number, 0) & bit:
                continue
            if isinstance(behind, tuple) and len(behind) == 2:  # a file, and functions of it
                table = self.record.table(behind[0])
                ran = [
                    function
                    for function in sorted(behind[1])
                    if table and {**table.ran("own", {function})}.get(number, 0) & bit
                ]
                behind = (FUNCTION, behind[0], (ran or sorted(behind[1]))[0])
            steps = []
            while isinstance(behind, tuple):
                steps.append(f"{behind[1]} {behind[2]}")
                behind = self.found.get(behind)
            yield ", from ".join([reason + (f": {behind}" if behind else ""), *steps])

    # -- following --------------------------------------------------------------------

    def push(self, kind: str, path: str, name: str) -> None:
        item = (kind, path, name)
        if item not in self.found:
            self.found[item] = self._source
            self._work.append(item)

    def run(self) -> Selected:
        paths, programs = self.record.paths, self.record.programs
        whole = {test: self.record.every_test(paths[test]) for test in self.record.unusable()}
        self.add(whole, "a test of the file failed when it was recorded by itself")
        self.add(programs.get("untraced python", {}), "started a Python that was not seen")
        self.add(programs.get("git content", {}), "reads the checkout through git")
        for path, names in self.since.tests():
            self.newer(path, names, "was written on main after the record was made")
        for change in self.changes:
            self.seed(change)
        for found in self.since.naming({path for c in self.changes for path in c.paths}):
            self.push(*found)
        self.listed_names()
        self.follow()
        self.strayed()
        for path in sorted(self._trying):
            self.tried(path)
        for tests, behind in self._guarded:
            self.tried_by(tests, "every test runs it, and no other that does is selected", behind)
        beside = {test: bits for test, bits in self.skipped.items() if test in self.tests}
        self.add(beside, "was skipped where the record was made, and others of its file run")
        return self.selected()

    def in_time(self) -> None:
        if time.monotonic() > self.end:
            raise Everything("the search ran out of time")

    def follow(self) -> None:
        while self._work:
            self.in_time()
            self._source = item = self._work.pop()
            kind, path, name = item
            (self.function if kind == FUNCTION else self.name)(path, name)
        self._source = None
        self.ran()

    def selected(self) -> Selected:
        names = self.record.paths
        return Selected({names[test]: bits for test, bits in self.tests.items()})

    def on_windows(self) -> Selected:
        """After `run`: the tests to run on Windows, when the record was made elsewhere.

        Added are the tests that were skipped there, and those that reach the change on
        Windows only: what a function calls when it finds itself on Windows, and a function
        no test ran, count as changed for whoever names them.
        """
        self.add(self.skipped, "was skipped where the record was made")
        done: set[Item] = set()
        while todo := self.found.keys() - done:
            done |= todo
            for self._source in todo:
                kind, path, name = self._source
                table = self.record.table(path)
                if kind != FUNCTION or table is None or name not in table.functions:
                    continue
                if not table.was_run(name):
                    self.push(NAME, path, name)
                for found in references(self.record, path, name):
                    if found[0] == FUNCTION and found[2] in self.branching(found[1]):
                        self.push(*found)
            self.follow()
        self.strayed()
        return self.selected()

    def branching(self, path: str) -> frozenset[str]:
        """The functions of a file that ask whether they run on Windows."""
        if not self._on_windows:
            self._on_windows = {*ON_WINDOWS, *self.flags()}
        if path not in self._branching:
            table = self.record.table(path)
            self._branching[path] = frozenset(
                unit
                for name in (self._on_windows if table else ())
                for is_function, unit in table.using(name)
                if is_function
            )
        return self._branching[path]

    def flags(self) -> Iterator[str]:
        """What a function uses to ask it through a name bound to the answer."""
        for word in ON_WINDOWS:
            for path in self.record.using(word):
                table = self.record.table(path)
                for is_function, unit in table.using(word) if table else ():
                    name = unit.rpartition(".")[2]
                    if not is_function and name.isidentifier():
                        yield from (name, "." + name)

    def newer(self, path: str, names: Collection[str], why: str) -> None:
        """Tests of a file that the record cannot answer for; some it may not even know."""
        table = self.record.table(path)
        assert table is not None
        self.add(table.ran("own", names), why, path)
        self.tests.setdefault(self.record.index[path], 0)

    def seed(self, change: Change) -> None:
        """What the diff itself changes in one file."""
        for path in change.paths:
            table = self.record.table(path)
            if table:
                self.add(table.readers(), "reads the file", path)
                self.bound(table.imports("read"))
            if change.moved or path in self.since.added:
                if table:
                    self.add(table.probers(), "asks whether it is there", path)
                    self.bound(table.imports("probed"))
                tests, modules = self.record.directory(path.rpartition("/")[0] or ".")
                self.add(tests, "lists the directory", path)
                self.bound(modules)
            if not change.folder:
                # Programs other than Python and git are not watched: one may run the file, or
                # read it.
                use = "other program in " + (path.partition("/")[0] if "/" in path else ".")
                self.add(self.record.programs.get(use, {}), "starts programs there", path)
        if change.moved:
            self.add(self.record.programs.get("git file list", {}), "lists files with git", path)
        self.asked(change)
        path = change.old or change.new
        if change.folder:
            return
        if TEST_FILE.fullmatch(path):
            self.add_file(path, "is edited")
        if path.endswith(".py"):
            self.python(change)

    def asked(self, change: Change) -> None:
        """Those who ask for files with certain words see this one, before the change or after."""
        texts = [
            (path, known[path])
            for path, known in ((change.old, self.old), (change.new, self.new))
            if path in known
        ]
        for question, tests, modules in self.record.questions:
            if any(question.about(path) and question.holds(text) for path, text in texts):
                self.add(tests, f"asks which files hold {question.shown()}", texts[0][0])
                self.bound(modules)

    def listed_names(self) -> None:
        """A test can look up the names it finds in a data file, and one of them is gone."""
        if not self._gone:
            return
        data = (":(glob)test/**", ":(glob,exclude)test/**/*.py")
        for path in self.repository.naming(self.head, sorted(self._gone), *data):
            table = self.record.table(path)
            if table:
                self.add(table.readers(), "reads a list with a name that is gone", path)
                self.bound(table.imports("read"))

    def python(self, change: Change) -> None:
        """The functions and names of one Python file that the diff changes."""
        old = parsed(self.old.get(change.old)) if change.old else NOTHING
        new = parsed(self.new.get(change.new)) if change.new else NOTHING
        path = change.old or change.new
        if old is None or new is None:
            raise Everything(f"{git_names.shown(path)} cannot be parsed")
        table = self.record.table(path)
        if table and code.shape(old) != code.shape(new):
            self.add(table.lookers(), "looks at what the module is made of", path)
            self.bound(table.imports("looked"))
        for function in digests_differ(old.functions, new.functions):
            self.push(FUNCTION, path, function)
            now = new.functions.get(function, "")
            if code.signature(now) != code.signature(old.functions[function]):
                # A call that Python refused never ran it, and may be taken now.
                self.push(NAME, path, function)
        # A new name can stand in front of an inherited attribute or a builtin, be listed, or be
        # one that a test wants not to be there.
        names = differing(old.symbols, new.symbols) | reordered(old, new)
        for name in names:
            self.push(NAME, path, name)
            owner, _, last = name.rpartition(".")
            if owner not in old.symbols or owner not in new.symbols:
                continue
            if last.startswith("__") and name not in old.functions:
                self.push(NAME, path, owner)  # an operator uses it without naming it
            else:
                self.handed(path, name)
        hidden = (new.symbols.keys() - old.symbols.keys()) & vars(builtins).keys()
        for name in code.users(new, hidden) if hidden else ():
            self.push(FUNCTION, path, name)
        for name in differing(old.docstrings, new.docstrings):
            self.push(NAME, path, name)
        if any(name.rpartition(".")[2].startswith("<") for name in names):
            # Something the module's body does changed: take all of the file as changed.
            for function in old.functions:
                self.push(FUNCTION, path, function)
            for name in old.symbols:
                self.push(NAME, path, name)
            self.initialized(path)
        for cls, constructor in new.constructors.items():
            before = old.constructors.get(cls)
            if before is None:
                continue
            fields = {f"{cls}.{field}" for field, _ in before.fields + constructor.fields}
            if constructor.is_tuple and fields & names:
                self.push(NAME, path, cls)
            elif not code.accepts_old_calls(before, constructor):
                self.push(NAME, path, cls)
        if path.startswith("src/"):
            gone = {name for name in old.symbols.keys() - new.symbols.keys() if name.isidentifier()}
            self._gone |= gone - self.from_elsewhere(old)
        if not TEST_FILE.fullmatch(path):
            self.automatic(path, old, new)
        self.trying(change, old, new)

    def trying(self, change: Change, old: code.Facts, new: code.Facts) -> None:
        """Note the files that import something they did not, or that is gone."""
        if code.imports(new) - code.imports(old):
            self._trying.add(change.new)
        gone = {name for name in old.symbols.keys() - new.symbols.keys() if "." not in name}
        for module in module_names(change.old) if change.old else ():
            for name in gone if change.new else {*gone, ""}:
                for file, unit in self.record.importing(module, name):
                    if item(self.record, file, unit)[0] == NAME:
                        self._trying.add(file)

    def loading(self, files: set[str]) -> Iterator[bundle.TestSet]:
        """The tests that import one of *files*: those that run something in it or a function
        that imports it, then those of each file that imports it at the top, and so on."""
        seen: set[str] = set()
        while files:
            seen |= files
            # pytest imports a conftest for the files below it.
            below = [self.below(file) for file in files if file.endswith("/conftest.py")]
            tests = self.whole(files.union(*below) & self.record.summary.keys())
            importing: dict[str, set[str]] = defaultdict(set)
            further = set()
            for module in {module for file in files for module in module_names(file)}:
                for row in self.record.imported_by(module):
                    kind, file, name = item(self.record, *row)
                    if kind == FUNCTION:
                        importing[file].add(name)
                    else:
                        further.add(file)
            join(tests, runners(self.record, importing))
            for file in files:
                self.in_time()
                table = self.record.table(file)
                join(tests, table.ran("own") if table else {})
            yield tests
            files = further - seen

    def tried(self, path: str) -> None:
        """Have the quickest of the tests that import a file do so, through as few others as
        possible."""
        for tests in self.loading({path}):
            if self.tried_by(tests, "imports a file with an import that can fail", path):
                return

    def tried_by(self, tests: bundle.TestSet, why: str, behind: Any) -> bool:
        """Whether one of *tests* runs. If none was selected, the quickest files of them are."""
        tests = {test: bits for test, bits in tests.items() if test not in self._deleted}
        if any(bits & self.tests.get(test, 0) for test, bits in tests.items()):
            return True
        running = {t: bits for t, bits in tests.items() if bits & ~self.skipped.get(t, 0)}
        seconds = {test: self.record.summary[self.record.paths[test]][1] for test in running}
        quickest = sorted(running, key=seconds.__getitem__)[:TRIALS]
        self.add({test: running[test] for test in quickest}, why, behind)
        return bool(running)

    def initialized(self, path: str) -> None:
        """The body of a module does something else for whoever imports it. That of a package
        runs before each module in it."""
        folder = path.removesuffix("__init__.py") if path.endswith("/__init__.py") else ""
        package = {f for f in self.record.paths if folder and f.startswith(folder)}
        for tests in self.loading({f for f in package if f.endswith(".py")} or {path}):
            self.add(tests, "imports it", path)

    def from_elsewhere(self, facts: code.Facts) -> set[str]:
        """What a file imports from outside the repository."""
        ours = {module.partition(".")[0] for module in self.record.modules}
        return {
            found.unit
            for found in facts.imports
            if not found.in_function
            and not found.level
            and found.module.partition(".")[0] not in ours
        }

    def automatic(self, path: str, old: code.Facts, new: code.Facts) -> None:
        """A fixture or hook that pytest now runs for every test below the file's folder."""
        for name in new.functions:
            hook = (
                name.startswith("pytest_")
                and name in old.functions
                and ".autouse" not in new.symbol_uses.get(name, ())
            )
            if code.runs_by_itself(new, name) and not (
                hook or new.symbols.get(name) == old.symbols.get(name)
            ):
                self.for_each_below(path, name, self.new[path], path)

    def below(self, path: str) -> set[str]:
        """The test files in the folder of a conftest and under it."""
        folder = path.rpartition("/")[0]
        return {file for file in self.record.summary if file.startswith(folder and folder + "/")}

    def for_each_below(self, path: str, name: str, text: str, behind: Any) -> None:
        """pytest runs *name* of *text* for each test of the file, or below the conftest."""
        if path in self.record.summary:
            self.add(self.whole({path}), "each test of its file runs it", behind)
        else:
            modules = self.modules_named(path, name, text)
            self.add_guarded(self.whole(self.below(path)), modules, behind)

    def function(self, path: str, name: str) -> None:
        """*name* does something else when it is called."""
        table = self.record.table(path)
        if table is not None and name in table.functions:
            self.bound(table.imports("ran", name))
        else:
            # Written or moved here since the record: whoever names it runs it.
            self.push(NAME, path, name)
        self.since.read(name.rpartition(".")[2])
        now = set(references(self.since, path, name))
        before = set(references(self.record, path, name)) if now else set()
        for found in now:
            # Who ran it is known only of a function that is still what it was for the record.
            if found not in before or found in self.since.rewritten(found[1]):
                self.push(*found)

    def bound(self, modules: Mapping[str, list[str] | None]) -> None:
        """What these modules made of it when they were imported is changed too."""
        if len(modules) > MAX_IMPORT_USERS:
            raise Everything(f"the import of {len(modules)} modules depends on the change")
        for module, names in modules.items():
            if module in self.record.summary:
                self.add_file(module, "uses it when imported")
                continue
            if names is None:
                table = self.record.table(module)
                names = list(table.symbols) if table else []
            for name in names:
                self.push(NAME, module, name)

    def name(self, path: str, name: str) -> None:
        """*name* means something else to whoever looks it up."""
        owner, _, last = name.rpartition(".")
        if last == UNFOLLOWED or last.startswith("<"):
            return
        table = self.record.table(path)
        if table and name in table.functions:
            self.push(FUNCTION, path, name)
        if table and owner and last != DOCSTRING:
            self.listed(path, table, owner, method=name in table.functions)
        for found in references(self.record, path, name):
            if found[1] not in self.since.files:
                self.push(*found)
        self.since.read(last)
        for found in references(self.since, path, name):
            self.push(*found)

    def handed(self, path: str, name: str) -> None:
        """An attribute is also taken off an instance in a file that does not import the class,
        which `references` leaves out: by tests that used the class as well."""
        cls, _, attribute = name.rpartition(".")
        known = {file for _, file, _ in references(self.record, path, name)}
        reading: bundle.TestSet = {}
        for file in self.record.using("." + attribute):
            table = self.record.table(file) if file not in known else None
            if table:
                units = {unit for is_function, unit in table.using("." + attribute) if is_function}
                join(reading, table.ran("own", units))
        if reading:
            using = self.using_class(path, cls)
            both = {test: bits & using[test] for test, bits in reading.items() if test in using}
            self.add(both, f"takes .{attribute} off something and used {cls}", path)

    def using_class(self, path: str, cls: str) -> bundle.TestSet:
        """The tests that ran a method of a class, or what names it or something made with it."""
        if (path, cls) not in self._using_class:
            ran = users(self.record, {(NAME, path, cls)})
            table = self.record.table(path)
            methods = table.functions if table else ()
            ran[path] |= {name for name in methods if name.startswith(cls + ".")}
            self._using_class[path, cls] = runners(self.record, ran)
        return self._using_class[path, cls]

    def listed(self, path: str, table: bundle.Table, cls: str, method: bool) -> None:
        """A library function that lists the class sees an attribute changed."""
        for what in ("members",) if method else ("members", "fields"):
            self.add(table.listed("own", what, cls), f"lists the {what} of {cls}")
            guarded = table.listed("guard", what, cls)
            if guarded:
                self.add_guarded(guarded, [path])
            self.bound(table.imports(what, cls))

    # -- the tests behind what was found ------------------------------------------------

    def ran(self) -> None:
        """Add the tests that ran the functions found."""
        functions: dict[str, set[str]] = defaultdict(set)
        for kind, path, name in self.found:
            if kind == FUNCTION:
                functions[path].add(name)
        for path, names in functions.items():
            table = self.record.table(path)
            guards = table.ran_functions("guard") if table else set()
            for name in names - guards:
                # Main wrote it, or made it one that pytest runs by itself, after the record.
                rewritten = (FUNCTION, path, name) in self.since.rewritten(path)
                if rewritten and code.runs_by_itself(self.since.facts(path), name):
                    self.for_each_below(path, name, self.since.texts[path], (path, {name}))
            if table is None:
                continue
            if path in self.record.summary and names - table.functions:
                self.newer(path, (), "")
            self.add(table.ran("own", names), "ran one of these", (path, names))
            for name in names & guards:
                modules = self.protected(path, name)
                self.add_guarded(table.ran("guard", {name}), modules, (path, {name}))

    def strayed(self) -> None:
        """Add the tests that ran a caller of a function found and, when recorded, went past
        it, if main has changed something else they used: they may run it now."""
        changed = [item for item in self.found if item[0] == FUNCTION] if self.since.met else []
        for path, names in users(self.record, changed).items():
            table = self.record.table(path)
            tests = table.ran("own", names) if table else {}
            self.add(
                {test: bits & self.since.met.get(test, 0) for test, bits in tests.items()},
                "ran one of these, which names a changed one, and main changed what it used since",
                (path, names),
            )

    def protected(self, path: str, name: str) -> frozenset[str] | None:
        """The modules that a fixture or hook every test runs looks after, in either version."""
        if (path, name) not in self._protected:
            texts = [
                text
                for text in (
                    self.old.get(path) or self.repository.texts(self.base, [path]).get(path),
                    self.new.get(path),
                )
                if text
            ]
            found = [self.modules_named(path, name, text) for text in texts]
            every = [modules for modules in found if modules is not None]
            self._protected[path, name] = frozenset().union(*every) if every else None
        return self._protected[path, name]

    def modules_named(self, path: str, name: str, text: str) -> frozenset[str] | None:
        """The product modules the function *name* of *text* names, or the constants it uses.
        None when it names none."""
        found = set()
        tree = ast.parse(text)
        function = _definition(tree, name.partition(".<locals>.")[0])
        if function is not None:
            named = _Named(tree, function)
            for string in named.strings:
                found |= self._modules_in(string)
            imports = [n for n in ast.walk(function) if isinstance(n, _IMPORTS)]
            imports += [
                node
                for node in ast.walk(tree)
                if isinstance(node, _IMPORTS)
                and any((a.asname or a.name).partition(".")[0] in named.names for a in node.names)
            ]
            for node in imports:
                found |= self._imported_modules(node, path)
        if path.startswith("src/") and (found or not path.endswith("conftest.py")):
            found.add(path)  # of a conftest too: another fixture there may read what it sets
        return frozenset(found) or None

    def _modules_in(self, text: str) -> set[str]:
        """Modules named by a string such as `kiro_crew.a.b`, `kiro_crew.a.b.name` or `kiro_crew.a.`."""
        if not text.startswith("kiro_crew."):
            return set()
        if text.endswith("."):
            return {path for name, path in self._modules.items() if name.startswith(text)}
        while text not in self._modules and "." in text:
            text = text.rpartition(".")[0]
        return {self._modules[text]} if text in self._modules and "." in text else set()

    def _imported_modules(self, node: ast.Import | ast.ImportFrom, path: str) -> set[str]:
        found = set()
        for alias in node.names:
            if isinstance(node, ast.Import):
                names = [alias.name]
            else:
                module = code.absolute(node.module or "", node.level, path)
                names = [f"{module}.{alias.name}", module]
            for name in names:
                if name in self._modules and name != "kiro_crew":
                    found.add(self._modules[name])
                    break
        return found


_IMPORTS = (ast.Import, ast.ImportFrom)


class _Named:
    """The names and strings in a function and in the module's constants it uses."""

    def __init__(self, tree: ast.Module, function: ast.AST) -> None:
        self.constants = {
            target.id: node.value
            for node in tree.body
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        }
        self.names: set[str] = set()
        self.strings: set[str] = set()
        self.add(function)

    def add(self, node: ast.AST) -> None:
        text = self.text(node)
        if text is not None:
            self.strings.add(text)
            return
        if isinstance(node, ast.Name) and node.id not in self.names:
            self.names.add(node.id)
            if node.id in self.constants:
                self.add(self.constants[node.id])
        for child in ast.iter_child_nodes(node):
            self.add(child)

    def text(self, node: ast.AST | None) -> str | None:
        """The string an expression such as `_ACP + "launch"` gives."""
        if isinstance(node, ast.Constant):
            return node.value if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            value = self.constants.get(node.id)
            return self.text(value) if isinstance(value, ast.Constant) else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self.text(node.left), self.text(node.right)
            return None if left is None or right is None else left + right
        return None


def _definition(tree: ast.Module, name: str) -> ast.AST | None:
    """The `def` of `function` or `Class.method`."""
    node: ast.AST | None = tree
    for part in name.split("."):
        node = next(
            (
                found
                for found in ast.walk(node or tree)
                if isinstance(found, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and found.name == part
            ),
            None,
        )
        if node is None:
            return None
    return node


def select(
    record: bundle.Record, root: Path, base: str, head: str, seconds: float = TIMEOUT_SECONDS
) -> tuple[Selected, Search | None]:
    """The tests the diff from *base* to *head* can affect."""
    search = None
    try:
        search = Search(record, Repository(root), base, head, seconds)
        return search.run(), search
    except Everything as why:
        return Selected({}, str(why)), search
