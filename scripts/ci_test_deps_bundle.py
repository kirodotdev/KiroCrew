"""Merge what the recording run wrote into one record of the suite, and read it again.

`scripts/ci_test_map.py` calls `build` with the directories that
`scripts/ci_test_deps_record.py` filled, one per shard, all recorded at the commit that is
checked out. `scripts/ci_test_deps_select.py` reads the file it makes. `check` refuses a
record that knows too little of the suite to trust.

The file is a zip of JSON members, so that a reader parses only what one diff asks for:

    meta.json            schema, commit, when it was built, how many tests
    paths.json           every file the record names; other members use its position here
    tests.json           {test file: [tests, seconds, those that failed by themselves, those skipped]}
    tests/<path>.json    the ids of its tests, and the seconds each took
    programs.json        {use: tests}: who started git or another program
    dirs.json            {directory: {"tests": who listed it, "imports": ...}}
    questions.json       {question: {"tests": who asked it, "imports": ...}}: who had the
                         files looked through for certain words (`ci_test_deps_words.py`)
    importers.json       {module: {name: [file, unit, ...]}}: who imports the name from it;
                         "" is the module itself
    names/<bucket>.json  {name: files that use it as `.NAME`}
    files/<path>.json    one file (`Table`): its units, which of them use a name, and who
                         ran, read, listed or looked at what

A unit is a function or a symbol of a file, and a name what it uses, as
`scripts/ci_test_deps_facts.py` has them.

A set of tests is `{test file: bits}`, one bit per test in the order of its ids. On
disk it is a list of `[bits, [test files]]`, where `*` stands for every test of the
file and each position is the distance from the one before.

Standard library only: CI reads the record with the system interpreter.
"""

from __future__ import annotations

import functools
import json
import multiprocessing
import os
import re
import subprocess
import sys
import tempfile
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from datetime import datetime, timezone
from multiprocessing.pool import ThreadPool
from pathlib import Path
from typing import Any, NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import ci_test_deps_facts as code  # noqa: E402  (path set immediately above)
import ci_test_deps_words as words  # noqa: E402

SCHEMA = 1
NAME_BUCKETS = 256
#: Parts of the build's own temporary files; each is merged by one process at a time.
SPILLS = 64
ALL = "*"
#: What the tracer calls code outside a function.
MODULE = "<module>"
#: A record of less than this share of the suite's tests, or of its test files, is refused.
#: Some 2% of the files below `test/` are not part of the recorded suite.
MIN_USABLE = 0.95
TEST_FILE = re.compile(r"test/(.*/)?(test_[^/]*|[^/]*_test)\.py")

TestSet = dict[int, int]


def bucket(name: str) -> int:
    return zlib.crc32(name.encode("utf-8", "surrogatepass")) % NAME_BUCKETS


def packed(tests: Mapping[str, Iterable[int]]) -> list[list[Any]]:
    """``{bits: test files}`` as it is stored."""
    rows: list[list[Any]] = []
    for bits, files in tests.items():
        last, steps = 0, []
        for index in sorted(files):
            steps.append(index - last)
            last = index
        rows.append([bits, steps])
    return rows


def unpacked(rows: Iterable[list[Any]], counts: list[int]) -> TestSet:
    """The stored rows as ``{test file: bits}``; *counts* says how many tests a file has."""
    found: TestSet = {}
    for bits, steps in rows:
        value = None if bits == ALL else int(bits, 16)
        index = 0
        for step in steps:
            index += step
            found[index] = found.get(index, 0) | (
                (1 << counts[index]) - 1 if value is None else value
            )
    return found


# -- building ---------------------------------------------------------------------------


def _facts(root: Path, path: str) -> tuple[str, code.Facts | None]:
    try:
        return path, code.read((root / path).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError, RecursionError):
        return path, None


#: What the tracer notes that belongs to no file, and where it is kept.
_SHARED = {"program": "programs", "listed": "listed", "asked": "asked"}


class _Spill(NamedTuple):
    """The work of one process."""

    number: int
    #: The parts of each of some test files.
    parts: list[list[str]]
    #: Every file's position in `paths.json`.
    index: dict[str, int]
    sight: _Sight
    directory: str


def _whole_files(files: Iterable[list[str]]) -> Iterator[tuple[int, dict[str, Any]]]:
    """The parts of each test file, numbered: one that ran in several slices has one for each.

    A file with a slice that gave none is left out. Its other tests would hide that the record
    does not know these, and what the record does not know at all runs whole.
    """
    for slices in files:
        found = []
        for name in slices:
            with open(name, encoding="utf-8", errors="surrogateescape") as file:
                found.append(json.load(file))
        if sum(len(part["tests"]) for part in found) == found[0]["of"]:
            yield from enumerate(found)


def _spill(job: _Spill) -> dict[str, Any]:
    """Split the parts of some test files by the file they used. Returns what is kept whole."""
    worker, parts, index, sight, directory = job
    rows: list[list[str]] = [[] for _ in range(SPILLS)]
    kept: dict[str, Any] = {"tests": {}, **{name: [] for name in _SHARED.values()}}
    for number, part in _whole_files(parts):
        test = index[part["file"]]
        kept["tests"].setdefault(part["file"], []).append(part["tests"])
        sight.add(part)
        for phase in ("guard", "own"):
            for kind, paths in part[phase].items():
                if kind in _SHARED:
                    kept[_SHARED[kind]] += [
                        (path, test, number, bits)
                        for path, groups in paths.items()
                        for bits in groups
                    ]
                    continue
                for path, groups in paths.items():
                    row = json.dumps([path, kind, phase, test, number, groups])
                    rows[zlib.crc32(path.encode("utf-8", "replace")) % SPILLS].append(row)
    for number, lines in enumerate(rows):
        with open(os.path.join(directory, f"{number}-{worker}"), "w", encoding="utf-8") as out:
            out.write("".join(line + "\n" for line in lines))
    return kept


class _Sight(NamedTuple):
    """What a test can see of the product without running it, and which tests look."""

    #: Test file -> the files of the modules it can look into: see `_modules_of`.
    modules: dict[str, list[str]]
    #: File of the tests -> the first lines of its functions that look (`code.LOOKS`), or
    #: `<module>` for its own statements.
    looking: dict[str, set[str]]

    def add(self, part: dict[str, Any]) -> None:
        """Note in the part of a test file what the record of its calls does not show.

        A test that had files looked through for certain words counts as a reader of each
        module it can look into: it does not see the files that do not answer, and it can
        look through a module in ways that leave no trace. One that looks at what things are
        made of counts as looking at these modules.
        """
        everyone = (1 << len(part["tests"])) - 1

        def union(sets: Iterable[str]) -> int:
            values = (everyone if bits == ALL else int(bits, 16) for bits in sets)
            return functools.reduce(int.__or__, values, 0)

        asking = union(
            bits
            for phase in ("guard", "own")
            for groups in part[phase].get("asked", {}).values()
            for bits in groups
        )
        looking = union(
            bits
            for path, groups in part["own"].get("ran", {}).items()
            if path in self.looking
            for bits, ran in groups.items()
            if not self.looking[path].isdisjoint(name.partition(" ")[0] for name in ran)
        )
        if MODULE in self.looking.get(part["file"], ()):
            looking = everyone
        named = part["own"].pop("imported", {})
        part["guard"].pop("imported", None)
        for kind, tests in (("read", asking), ("looked", looking)):
            if not tests:
                continue
            seen = part["own"].setdefault(kind, {})
            for path in self.modules.get(part["file"], ()):
                seen.setdefault(path, {})[f"{tests:x}"] = [""]
            for path, groups in named.items():
                both = tests & union(groups)
                if both:
                    seen.setdefault(path, {})[f"{both:x}"] = [""]


class _Slices:
    """Where the tests of each part of a test file begin among all its tests."""

    def __init__(self, starts: dict[int, list[int]], counts: dict[int, int]) -> None:
        self.starts = starts
        self.counts = counts

    def bits(self, test: int, number: int, bits: str) -> str:
        """The bits of one part, as bits of the whole file."""
        starts = self.starts[test]
        if len(starts) == 1:
            return bits
        end = starts[number + 1] if number + 1 < len(starts) else self.counts[test]
        value = (1 << (end - starts[number])) - 1 if bits == ALL else int(bits, 16)
        return f"{value << starts[number]:x}"


def _merge(job: tuple[int, str, _Slices]) -> dict[str, dict[str, Any]]:
    """The tables of the files in one spill: who ran, read and listed what."""
    number, directory, slices = job
    ran: dict[tuple[str, str], dict[tuple[str, ...], dict[str, list[int]]]] = {}
    seen: dict[tuple[str, str], dict[str, list[int]]] = {}
    listed: dict[tuple[str, str, str, str], dict[str, list[int]]] = {}
    for name in sorted(Path(directory).glob(f"{number}-*")):
        with open(name, encoding="utf-8") as file:
            for line in file:
                path, kind, phase, test, part, groups = json.loads(line)
                for bits, names in groups.items():
                    whole = slices.bits(test, part, bits)
                    if kind == "ran":
                        table: Any = ran.setdefault((path, phase), {}).setdefault(
                            tuple(sorted(names)), {}
                        )
                        table.setdefault(whole, []).append(test)
                    elif kind in ("read", "probed", "looked"):
                        seen.setdefault((path, kind), {}).setdefault(whole, []).append(test)
                    else:
                        for cls in names:
                            key = (path, phase, kind, cls)
                            listed.setdefault(key, {}).setdefault(whole, []).append(test)
    tables: dict[str, dict[str, Any]] = {}
    for (path, phase), entries in ran.items():
        rows = [(names, packed(tests)) for names, tests in entries.items()]
        tables.setdefault(path, {})[phase] = rows
    for (path, kind), tests in seen.items():
        tables.setdefault(path, {})[kind] = packed(tests)
    for (path, phase, kind, cls), tests in listed.items():
        tables.setdefault(path, {}).setdefault(f"{phase} {kind}", {})[cls] = packed(tests)
    return tables


def functions_of(known: code.Facts | None) -> Callable[[str], set[str]]:
    """What the tracer calls a function of this file -> the names the file's facts give it.

    The line decides (`ci_test_deps_trace.function_of`), and the name counts too when the file
    has a function of it. A lambda or comprehension is part of the function it is written in.
    """
    first = {begin: name for begin, _, name in known.lines} if known else {}

    @functools.lru_cache(None)
    def named(ran: str) -> set[str]:
        line, _, name = ran.partition(" ")
        if not name or known is None:
            return {name or ran}
        while name.endswith(">"):
            name = name.rpartition(".<locals>.")[0]
        at = first.get(int(line)) or code.function_at(known.lines, int(line))
        return {found for found in (at, name) if found in known.functions} or {MODULE}

    return named


def _imported(
    parts: Iterable[Path],
    facts: Mapping[str, code.Facts | None],
    functions: Callable[[str], Callable[[str], set[str]]],
) -> dict[tuple[str, str, str], dict[str, list[str] | None]]:
    """Key -> module -> the names bound by the statements of its body that used it.

    None in place of the names: the line is in no statement, so any of them may depend on it.
    """
    users: dict[tuple[str, str, str], dict[str, set[str] | None]] = defaultdict(dict)
    seen = set()
    for directory in parts:
        for file in sorted((directory / "imports").glob("*.json")):
            if file.name in seen:
                continue
            seen.add(file.name)
            part = json.loads(file.read_text(encoding="utf-8", errors="surrogateescape"))
            module = part["module"]
            known = facts.get(module)
            bound = functools.lru_cache(None)(
                functools.partial(code.bound_at, known.statements if known else ())
            )
            for line, kind, path, used in part["uses"]:
                names = bound(line)
                for name in functions(path)(used) if kind == "ran" else (used,):
                    table = users[kind, path, name]
                    before = table.get(module, set())
                    table[module] = None if names is None or before is None else before | names
    return {
        key: {m: None if names is None else sorted(names) for m, names in table.items()}
        for key, table in users.items()
    }


def _tracked(root: Path) -> list[str]:
    """The Python files of the commit."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--", "*.py"], cwd=root, check=True, capture_output=True
    ).stdout.decode("utf-8", "surrogateescape")
    return sorted(name for name in out.split("\0") if name)


def _modules_of(facts: Mapping[str, code.Facts | None]) -> dict[str, list[str]]:
    """Test file -> the product's files it can look into.

    They are the modules that the file imports, or a helper of the tests it imports does, and
    those that a table in one of them names: a facade lists its parts so.
    """
    product = {code.module_name(path): path for path in facts if path.startswith("src/")}
    helpers = {path.rpartition("/")[2][:-3]: path for path in facts if path.startswith("test/")}
    seen: dict[str, set[str]] = {}
    for path in helpers.values():
        known = facts[path]
        if known:
            seen[path] = {name for name, _ in imported(known, path)} | known.named
    found = {}
    for path, names in seen.items():
        if TEST_FILE.fullmatch(path):
            stems = {name.rpartition(".")[2] for name in names} & helpers.keys()
            names = names.union(*(seen.get(helpers[stem], ()) for stem in stems))
            files = {product[name] for name in names & product.keys()}
            tables = (known.named for file in files if (known := facts[file]))
            parts = set().union(*tables) & product.keys()
            found[path] = sorted(files | {product[name] for name in parts})
    return found


def _looking(facts: Mapping[str, code.Facts | None]) -> dict[str, set[str]]:
    """Where the files of the tests look at what things are made of: `_Sight.looking`.

    Not the conftests, whose fixtures every test runs: they look at what a test gives them.
    """
    found = {}
    for path, known in facts.items():
        if known and path.startswith("test/") and "/conftest" not in path:
            uses = known.function_uses
            lines = {str(first) for first, _, name in known.lines if code.LOOKS & uses[name]}
            if any(map(code.LOOKS.intersection, known.symbol_uses.values())):
                lines.add(MODULE)
            if lines:
                found[path] = lines
    return found


def _looked_at_import(
    facts: Mapping[str, code.Facts | None],
) -> dict[tuple[str, str, str], dict[str, list[str] | None]]:
    """What `_imported` returns, for the modules of the product whose statements look."""
    product = {code.module_name(path): path for path in facts if path.startswith("src/")}
    found: dict[tuple[str, str, str], dict[str, list[str] | None]] = defaultdict(dict)
    for path in product.values():
        known = facts[path]
        names = (
            [name for name, uses in known.symbol_uses.items() if code.LOOKS & uses] if known else []
        )
        if known and names:
            at_import = known._replace(imports=[i for i in known.imports if not i.in_function])
            modules = {name for name, _ in imported(at_import, path)} | known.named
            for module in modules & product.keys():
                found["looked", product[module], ""][path] = names
    return found


def _commit(root: Path) -> str:
    done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True)
    return done.stdout.decode().strip()


def units(facts: code.Facts) -> dict[str, Any]:
    """The part of a file's table that its text alone gives."""
    names = [*facts.functions, *facts.symbols]
    uses: dict[str, list[int]] = defaultdict(list)
    for position, unit in enumerate(names):
        function = position < len(facts.functions)
        for name in (facts.function_uses if function else facts.symbol_uses)[unit]:
            uses[name].append(position)
    return {"units": names, "functions": len(facts.functions), "uses": uses}


def build(parts: list[Path], out: Path, root: Path, jobs: int) -> dict[str, Any]:
    """Write the record of *parts* to *out*; returns its `meta`."""
    files = sorted(str(p) for directory in parts for p in (directory / "tests").glob("*.json"))
    sources = _tracked(root)
    workers = multiprocessing.Pool(jobs) if jobs > 1 else ThreadPool(1)
    with workers as pool, tempfile.TemporaryDirectory(dir=out.parent) as spill:
        facts = dict(pool.imap_unordered(functools.partial(_facts, root), sources, chunksize=40))
        paths = {path: index for index, path in enumerate(sources)}
        # One process numbers all slices of a test file: the first half of their names is the same.
        slices_of: dict[str, list[str]] = defaultdict(list)
        for name in files:
            slices_of[os.path.basename(name).partition("-")[0]].append(name)
        balanced: list[list[list[str]]] = [[] for _ in range(jobs)]
        for number, names in enumerate(slices_of.values()):
            balanced[number % jobs].append(names)
        sight = _Sight(_modules_of(facts), _looking(facts))
        work = [_Spill(n, names, paths, sight, spill) for n, names in enumerate(balanced)]
        kept = pool.map(_spill, work, chunksize=1)
        tests = {name: slices for result in kept for name, slices in result["tests"].items()}
        starts, counts = {}, {}
        for name, slices_ in tests.items():
            begins, total = [], 0
            for tests_ in slices_:
                begins.append(total)
                total += len(tests_)
            starts[paths[name]], counts[paths[name]] = begins, total
        slices = _Slices(starts, counts)
        tables: dict[str, dict[str, Any]] = {}
        for merged in pool.imap_unordered(_merge, [(n, spill, slices) for n in range(SPILLS)]):
            tables.update(merged)
    functions = functools.lru_cache(None)(lambda path: functions_of(facts.get(path)))
    for path, table in tables.items():
        for phase in ("guard", "own"):
            table[phase] = [
                [sorted(set().union(*map(functions(path), names))), tests_]
                for names, tests_ in table.get(phase, ())
            ]
    users = {**_imported(parts, facts, functions), **_looked_at_import(facts)}
    writer = _Writer(out, paths)
    writer.tests(tests)
    writer.shared(kept, slices, users)
    writer.tables(tables, facts, users)
    return writer.finish(root, tests)


def _member(path: str) -> str:
    """Where the table of a file is kept. A name that is no text, which a test may ask for,
    is spelled out: a zip cannot hold it."""
    return f"files/{path.encode('utf-8', 'xmlcharrefreplace').decode()}.json"


class _Writer:
    def __init__(self, out: Path, paths: dict[str, int]) -> None:
        self.paths = paths
        self.zip = zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6)

    def put(self, member: str, value: Any) -> None:
        text = json.dumps(value, separators=(",", ":"))
        self.zip.writestr(member, text.encode("utf-8", "surrogatepass"))

    def tests(self, tests: Mapping[str, list[list[Any]]]) -> None:
        summary = {}
        for name, slices in tests.items():
            rows = [row for part in slices for row in part]
            unusable = sum(1 << bit for bit, row in enumerate(rows) if not row[2])
            skipped = sum(1 << bit for bit, row in enumerate(rows) if row[3])
            seconds = round(sum(row[1] for row in rows), 2)
            summary[name] = [len(rows), seconds, f"{unusable:x}", f"{skipped:x}"]
            self.put(f"tests/{name}.json", [[row[0] for row in rows], [row[1] for row in rows]])
        self.put("tests.json", summary)

    def shared(
        self,
        kept: Iterable[Mapping[str, Any]],
        slices: _Slices,
        users: Mapping[tuple[str, str, str], Mapping[str, Any]],
    ) -> None:
        """What has no file to belong to: programs, directories and questions."""
        found: dict[str, dict[str, dict[str, set[int]]]] = {name: {} for name in _SHARED.values()}
        for result in kept:
            for kind, sets in found.items():
                for name, test, number, bits in result[kind]:
                    whole = slices.bits(test, number, bits)
                    sets.setdefault(name, {}).setdefault(whole, set()).add(test)
        self.put("programs.json", {name: packed(sets) for name, sets in found["programs"].items()})
        for kind, member in (("listed", "dirs.json"), ("asked", "questions.json")):
            known: dict[str, dict[str, Any]] = {
                name: {"tests": packed(sets)} for name, sets in found[kind].items()
            }
            for (used, name, _), modules in users.items():
                if used == kind:
                    known.setdefault(name, {"tests": []})["imports"] = dict(modules)
            self.put(member, known)

    def tables(
        self,
        tables: dict[str, dict[str, Any]],
        facts: Mapping[str, code.Facts | None],
        users: Mapping[tuple[str, str, str], Mapping[str, Any]],
    ) -> None:
        for (kind, path, name), modules in users.items():
            if kind in ("ran", "read", "probed", "fields", "members", "looked"):
                table = tables.setdefault(path, {})
                table.setdefault("imports", {}).setdefault(kind, {})[name] = modules
        mentions: dict[str, list[int]] = defaultdict(list)
        importers: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
        for path, known in facts.items():
            if known is None:
                continue
            table = tables.setdefault(path, {})
            table.update(units(known))
            for name in table["uses"]:
                if name[0] == ".":
                    mentions[name].append(self.paths[path])
            for (module, name), found in imported(known, path).items():
                importers[module][name] += [n for unit in found for n in (self.paths[path], unit)]
        for path, table in tables.items():
            self.put(_member(path), table)
        self.put("importers.json", importers)
        buckets: list[dict[str, list[int]]] = [{} for _ in range(NAME_BUCKETS)]
        for name, found in mentions.items():
            buckets[bucket(name)][name] = sorted(found)
        for number, names in enumerate(buckets):
            self.put(f"names/{number}.json", names)

    def finish(self, root: Path, tests: Mapping[str, list[list[Any]]]) -> dict[str, Any]:
        rows = [row for slices in tests.values() for part in slices for row in part]
        meta = {
            "schema": SCHEMA,
            "commit": _commit(root),
            "python": "{}.{}".format(*sys.version_info),
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "test_files": len(tests),
            "tests": len(rows),
            "usable": sum(bool(row[2]) for row in rows),
        }
        self.put("paths.json", list(self.paths))
        self.put("meta.json", meta)
        self.zip.close()
        return meta


def imported(facts: code.Facts, path: str) -> dict[tuple[str, str], list[int]]:
    """(module, name) -> the units of *path* that import it; no name for the module itself."""
    functions = {name: position for position, name in enumerate(facts.functions)}
    symbols = {name: len(functions) + position for position, name in enumerate(facts.symbols)}
    found: dict[tuple[str, str], list[int]] = defaultdict(list)
    for entry in facts.imports:
        unit = (functions if entry.in_function else symbols)[entry.unit]
        module = code.absolute(entry.module, entry.level, path)
        found[module, entry.name].append(unit)
        if entry.name:  # `from package import module` binds the module
            found[f"{module}.{entry.name}" if module else entry.name, ""].append(unit)
    return found


# -- reading ----------------------------------------------------------------------------


class Table:
    """What the record knows of one file."""

    def __init__(self, raw: Mapping[str, Any], record: Record) -> None:
        self._raw = raw
        self._record = record
        self._ran: set[str] | None = None
        units = raw.get("units", [])
        self.functions = frozenset(units[: raw.get("functions", 0)])
        self.symbols = tuple(units[raw.get("functions", 0) :])

    def unit(self, position: int) -> tuple[bool, str]:
        """Whether a unit is a function, and its name."""
        return position < self._raw["functions"], self._raw["units"][position]

    def using(self, name: str) -> Iterator[tuple[bool, str]]:
        """The units that use *name*."""
        return map(self.unit, self._raw.get("uses", {}).get(name, ()))

    def ran(self, phase: str, functions: Collection[str] | None = None) -> TestSet:
        """The tests that ran one of *functions* (None: of all in the file) in *phase*."""
        rows = [
            row
            for names, tests in self._raw.get(phase, ())
            if functions is None or any(name in functions for name in names)
            for row in tests
        ]
        return self._record.tests(rows)

    def ran_functions(self, phase: str) -> set[str]:
        return {name for names, _ in self._raw.get(phase, ()) for name in names}

    def was_run(self, function: str) -> bool:
        """Whether any test ran *function*, or the import of any module did."""
        if self._ran is None:
            self._ran = self.ran_functions("own") | self.ran_functions("guard")
            self._ran |= self._raw.get("imports", {}).get("ran", {}).keys()
        return function in self._ran

    def readers(self) -> TestSet:
        return self._record.tests(self._raw.get("read", ()))

    def probers(self) -> TestSet:
        """The tests that asked whether it is there."""
        return self._record.tests(self._raw.get("probed", ()))

    def lookers(self) -> TestSet:
        """The tests that look at what the modules they import are made of, this one among them."""
        return self._record.tests(self._raw.get("looked", ()))

    def listed(self, phase: str, what: str, cls: str) -> TestSet:
        """The tests that had a library function list the `fields` or `members` of *cls*."""
        return self._record.tests(self._raw.get(f"{phase} {what}", {}).get(cls, ()))

    def imports(self, kind: str, name: str = "") -> Mapping[str, list[str] | None]:
        """Module -> names bound by what its body did with this file: see `_imported`."""
        return self._raw.get("imports", {}).get(kind, {}).get(name, {})


class Record:
    """A record file, read piece by piece."""

    def __init__(self, file: Path) -> None:
        self.path = file
        self._zip = zipfile.ZipFile(file)
        self._members = frozenset(self._zip.namelist())
        self.meta = self._load("meta.json")
        if not isinstance(self.meta, dict) or self.meta.get("schema") != SCHEMA:
            raise ValueError(f"not a schema-{SCHEMA} record")
        self.paths: list[str] = self._load("paths.json")
        self.summary: dict[str, list[Any]] = self._load("tests.json")
        self.index = {path: number for number, path in enumerate(self.paths)}
        self.modules = {code.module_name(path) for path in self.paths if path.endswith(".py")}
        self._counts = [0] * len(self.paths)
        for name, (count, *_) in self.summary.items():
            self._counts[self.index[name]] = count
        self._tables: dict[str, Table | None] = {}
        self._names: dict[int, dict[str, list[int]]] = {}
        self.programs = {use: self.tests(rows) for use, rows in self._load("programs.json").items()}
        self._directories = self._load("dirs.json")
        #: Each question with the tests that asked it, and the modules that did when imported.
        self.questions: list[tuple[words.Question, TestSet, Mapping[str, list[str] | None]]] = [
            (words.read(text), self.tests(found["tests"]), found.get("imports", {}))
            for text, found in self._load("questions.json").items()
        ]
        self._importers: dict[str, dict[str, list[int]]] = self._load("importers.json")

    def _load(self, member: str) -> Any:
        return json.loads(self._zip.read(member).decode("utf-8", "surrogatepass"))

    def tests(self, rows: Iterable[list[Any]]) -> TestSet:
        return unpacked(rows, self._counts)

    def every_test(self, path: str) -> int:
        """The bits of all tests of a test file; 0 when the record has none of it."""
        return (1 << self._counts[self.index[path]]) - 1 if path in self.index else 0

    def unusable(self) -> TestSet:
        """The tests that failed when they were recorded, each in a process of its own."""
        return self._marked(2)

    def skipped(self) -> TestSet:
        """The tests that were skipped where the record was made."""
        return self._marked(3)

    def _marked(self, column: int) -> TestSet:
        found = {self.index[name]: int(row[column], 16) for name, row in self.summary.items()}
        return {test: bits for test, bits in found.items() if bits}

    def ids(self, path: str) -> tuple[list[str], list[float]]:
        ids, seconds = self._load(f"tests/{path}.json")
        return ids, seconds

    def table(self, path: str) -> Table | None:
        if path not in self._tables:
            member = _member(path)
            known = member in self._members
            self._tables[path] = Table(self._load(member), self) if known else None
        return self._tables[path]

    def using(self, name: str) -> Iterator[str]:
        """The files that use *name*, one with a leading dot."""
        number = bucket(name)
        if number not in self._names:
            self._names[number] = self._load(f"names/{number}.json")
        return (self.paths[index] for index in self._names[number].get(name, ()))

    def importing(self, module: str, name: str) -> Iterator[tuple[str, int]]:
        """Each file and position of a unit that imports *name* from *module*."""
        rows = self._importers.get(module, {}).get(name, ())
        return ((self.paths[file], unit) for file, unit in zip(rows[::2], rows[1::2]))

    def imported_by(self, module: str) -> Iterator[tuple[str, int]]:
        """Each file and position of a unit that imports *module*, or a name from it."""
        for name in self._importers.get(module, {}):
            yield from self.importing(module, name)

    def importers(self, module: str) -> set[str]:
        """The files that import *module*, or a name from it."""
        return {file for file, _ in self.imported_by(module)}

    def directory(self, path: str) -> tuple[TestSet, Mapping[str, list[str] | None]]:
        """The tests that listed a directory, and the modules that did when imported."""
        found = self._directories.get(path, {})
        return self.tests(found.get("tests", ())), found.get("imports", {})


# -- judging ----------------------------------------------------------------------------


def check(record: Record, root: Path) -> str | None:
    """Why the record must not be used, or None. *root* is the checkout it was made of."""
    meta = record.meta
    suite = sum(1 for path in _tracked(root) if TEST_FILE.fullmatch(path))
    if meta["test_files"] < MIN_USABLE * suite:
        return f"only {meta['test_files']} of {suite} test files were recorded"
    if meta["usable"] < MIN_USABLE * meta["tests"]:
        return f"only {meta['usable']} of {meta['tests']} tests have a usable record"
    return None


def run_whole(record: Record) -> list[str]:
    """The files every diff runs whole (`Search.run`), the slowest first, for who can mend them."""
    found = []
    for test, bits in record.unusable().items():
        names, seconds = record.ids(record.paths[test])
        failed = [name for bit, name in enumerate(names) if bits >> bit & 1]
        found.append((sum(seconds), record.paths[test], f"{len(failed)}, such as {failed[0]}"))
    if not found:
        return []
    title = "Every diff runs these files whole: a test of theirs fails when it runs by itself."
    return [
        title,
        *(f"- {s:.0f} s {path}: {what}" for s, path, what in sorted(found, reverse=True)),
    ]
