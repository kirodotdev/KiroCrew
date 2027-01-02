"""A small repository with a record of its tests written by hand, to test test selection on.

The recorder itself needs Linux and Python 3.12 (`test/test_ci_test_deps_record.py`); what
reads its records does not.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from scripts import ci_test_deps_bundle as bundle
from scripts import ci_test_deps_facts as facts
from scripts import ci_test_deps_words as words

Functions = Mapping[str, Sequence[str]]


@dataclass(frozen=True)
class Used:
    """What one test used: functions and classes by file, files and directories by name."""

    ran: Functions = field(default_factory=dict)
    read: Sequence[str] = ()
    listed: Sequence[str] = ()
    #: Files and directories it asked for, whether they are there or not.
    probed: Sequence[str] = ()
    fields: Functions = field(default_factory=dict)
    members: Functions = field(default_factory=dict)
    programs: Sequence[str] = ()
    asked: Sequence[str] = ()
    #: Modules imported by a name in a string.
    imported: Sequence[str] = ()
    #: What ran for it in the autouse fixtures of a conftest.
    guard: Functions = field(default_factory=dict)
    seconds: float = 1.0
    usable: bool = True
    skipped: bool = False

    def keys(self, project: Project) -> tuple[set[tuple[str, str, str]], set[tuple[str, str, str]]]:
        own = {("ran", path, name) for path, name in project.traced(self.ran)}
        own |= {("read", path, "") for path in self.read}
        own |= {("listed", path, "") for path in self.listed}
        own |= {("probed", path, "") for path in self.probed}
        own |= {("program", use, "") for use in self.programs}
        own |= {("asked", question, "") for question in self.asked}
        own |= {("imported", path, "") for path in self.imported}
        for kind, classes in (("fields", self.fields), ("members", self.members)):
            own |= {(kind, path, name) for path, names in classes.items() for name in names}
        return {("ran", path, name) for path, name in project.traced(self.guard)}, own


class Project:
    """A git repository below *root*."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True)
        self.git("init", "-q")

    def git(self, *args: str) -> str:
        identity = ("user.name=t", "user.email=t@example.invalid", "commit.gpgsign=false")
        options = [word for setting in identity for word in ("-c", setting)]
        return subprocess.run(
            ["git", *options, "-c", "core.autocrlf=false", *args],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        ).stdout.strip()

    def commit(self, files: Mapping[str, str | None], on: str = "") -> str:
        """Commit *files* (None removes one) on top of *on*, or of what is checked out."""
        if on:
            self.git("checkout", "-q", "--detach", on)
        for name, text in files.items():
            path = self.root / name
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "change")
        return self.git("rev-parse", "HEAD")

    def text(self, path: str) -> str:
        return (self.root / path).read_text(encoding="utf-8")

    def traced(self, functions: Functions) -> Iterable[tuple[str, str]]:
        """The functions as the tracer calls them, by the line they begin at."""
        for path, names in functions.items():
            begins = {name: first for first, _, name in facts.read(self.text(path)).lines}
            for name in names:
                yield path, name if name == bundle.MODULE else f"{begins[name]} {name}"

    def record(
        self,
        out: Path,
        tests: Mapping[str, Mapping[str, Used]],
        imports: Mapping[str, Sequence[tuple[str, str, str, str]]] | None = None,
    ) -> bundle.Record:
        """The record of what is checked out.

        *imports*: module -> what its statements used when it was imported, each as the
        beginning of the statement, then kind, path and name.
        """
        parts = out.with_suffix(".parts")
        for kind in ("tests", "imports"):
            (parts / kind).mkdir(parents=True)
        for number, (file, used) in enumerate(tests.items()):
            (parts / "tests" / f"{number}-0.json").write_text(
                json.dumps(self._part(file, used)), encoding="utf-8"
            )
        for number, (module, uses) in enumerate((imports or {}).items()):
            rows = []
            for statement, kind, path, name in uses:
                lines = self.text(module).splitlines()
                line = next(n for n, text in enumerate(lines, 1) if text.startswith(statement))
                if kind == "ran":
                    ((_, name),) = self.traced({path: [name]})
                rows.append([line, kind, path, name])
            (parts / "imports" / f"{number}.json").write_text(
                json.dumps({"module": module, "uses": rows}), encoding="utf-8"
            )
        bundle.build([parts], out, self.root, jobs=1)
        return bundle.Record(out)

    def _part(self, file: str, tests: Mapping[str, Used]) -> dict[str, Any]:
        part: dict[str, Any] = {
            "file": file,
            "of": len(tests),
            "tests": [[name, use.seconds, use.usable, use.skipped] for name, use in tests.items()],
            "guard": {},
            "own": {},
        }
        for bit, used in enumerate(tests.values()):
            for phase, keys in zip(("guard", "own"), used.keys(self)):
                for kind, path, name in sorted(keys):
                    groups = part[phase].setdefault(kind, {}).setdefault(path, {})
                    groups.setdefault(f"{1 << bit:x}", []).append(name)
        return part


# -- one that the tests of the search, the verdict and the CI step share ---------------

FILES = {
    "setup.cfg": "[tool:pytest]\ntestpaths = test\n",
    "test/conftest.py": """
import pytest

CLOCK = "kiro_crew.clock"


@pytest.fixture(autouse=True)
def reset_clock():
    forget(CLOCK)


@pytest.fixture
def sized():
    forget("kiro_crew.sizes")


@pytest.fixture
def pytest_sized():
    forget("kiro_crew.sizes")


def forget(name):
    return name
""",
    "docs/guide.md": "guide\n",
    "docs/words.md": "seldom heard\n",
    "scripts/start.sh": "true\n",
    "data/scale.txt": "2\n",
    "src/kiro_crew/__init__.py": "",
    "src/kiro_crew/clock.py": "def now():\n    return 0\n",
    "src/kiro_crew/sizes.py": """
SIDE = 2


def grow(size):
    return size * 2


def shrink(size):
    return size / 2


def spare():
    return 3
""",
    "src/kiro_crew/shapes.py": """
import sys

from kiro_crew import sizes
from kiro_crew.sizes import SIDE, grow

AREA = grow(SIDE)


def area():
    return AREA


def half():
    return sizes.shrink(4) or sizes.spare()


def edge():
    return sizes.shrink(2) if sys.platform == "win32" else 1


class Square:
    corners = 4
    sides = 4

    def name(self):
        return "square"


def count(shape):
    return shape.corners


def square():
    return Square()
""",
    # It names no class of the attribute it reads.
    "src/kiro_crew/corners.py": "from kiro_crew import quiet\n\n\ndef sharp(shape):\n    return shape.corners > 3\n",
    "src/kiro_crew/quiet.py": "SPARE = 1\n",
    "src/kiro_crew/helps.py": "from kiro_crew.clock import now\n\n\ndef text():\n    return now.__doc__\n",
    "src/kiro_crew/pairs.py": """
from typing import NamedTuple


class Pair(NamedTuple):
    first: int
    second: int = 2


def pair():
    return Pair(1)
""",
    "src/kiro_crew/levels.py": """
from kiro_crew.pack.inner import DEPTH
from kiro_crew.sizes import spare


def level():
    return DEPTH if DEPTH < 2 else spare()
""",
    "src/kiro_crew/pack/__init__.py": "from kiro_crew.pack.inner import DEPTH\n",
    "src/kiro_crew/pack/inner.py": "DEPTH = 1\n",
    "src/kiro_crew/pack/conftest.py": """
import pytest


@pytest.fixture
def side():
    return 1
""",
    "src/kiro_crew/pack/test_inner.py": "from kiro_crew.pack import inner\n\n\ndef test_inner():\n    pass\n",
    # Nothing its tests use is a fixture of it.
    "src/kiro_crew/bare/conftest.py": "import pytest\n",
    "src/kiro_crew/bare/test_bare.py": "def test_bare():\n    pass\n",
    "src/kiro_crew/user.py": """
import os

from kiro_crew import pack, sizes

WINDOWS = os.name == "nt"


def use():
    return pack.DEPTH


def lift():
    return sizes.shrink(1) if WINDOWS else 0


def girth():
    return getattr(sizes, "GIRTH", 0)
""",
    "test/names.json": '["shrink"]\n',
    "test/windows-collect-ignore.txt": "test_always.py  # needs a socket\n",
    ".github/workflows/ci.yml": """
          filters: |
            backend:
              - 'src/**'
            windows:
              - '**/*win32*'
              # A reason may stand between them.
              - 'src/kiro_crew/clock.py'
            docs:
              - 'docs/**'
""",
    "test/test_shapes.py": "def test_area():\n    pass\n",
    "test/test_pack.py": """
import pytest

pytest.importorskip("json")


def test_deep():
    pass


@pytest.mark.skip
def test_only_elsewhere():
    pass
""",
    # No test calls the second, so none imports what it would.
    "test/test_clock.py": "def test_now():\n    pass\n\n\ndef helper():\n    from kiro_crew import quiet\n\n    return quiet\n",
    "test/test_files.py": """
PLACES = ['docs']


def test_guide():
    pass


def test_docs():
    return PLACES


class TestFolders:
    depth = 1

    def test_deep_down(self):
        pass
""",
    "test/test_always.py": "def test_broken():\n    pass\n",
    "test/test_state.py": "def test_history():\n    pass\n",
    "test/test_guards.py": "from kiro_crew import spoken\n\n\ndef test_words():\n    pass\n",
    "src/kiro_crew/spoken.py": "def unused():\n    return 1\n",
    "src/kiro_crew/loaded.py": "def unused():\n    return 1\n",
    # A facade: it lists its parts by name, and the tests reach them through it alone.
    "src/kiro_crew/front.py": 'PARTS = ("kiro_crew.part",)\nload(PARTS)\n',
    "src/kiro_crew/part.py": """
LIMIT = 1


class Engine:
    def start(self, speed):
        return speed
""",
    "src/kiro_crew/inventory.py": "from kiro_crew import part\n\nNAMES = dir(part)\n\n\ndef names():\n    return NAMES\n",
    "test/looking.py": "from kiro_crew import front\n\n\ndef members(thing):\n    return sorted(vars(thing))\n",
    "test/test_looks.py": """
import inspect

import looking


def test_members():
    assert looking.members(looking.front)


def test_signature():
    inspect.signature(looking.front.Engine.start)


def test_runs():
    looking.front.Engine()


def test_names():
    pass
""",
}
SHAPES, SIZES = "src/kiro_crew/shapes.py", "src/kiro_crew/sizes.py"
#: The conftest's fixture runs for every test.
GUARD = {"test/conftest.py": ["reset_clock", "forget"]}


def used(**what: Any) -> Used:
    return Used(guard=GUARD, **what)


#: The Markdown files that hold both words.
SELDOM = words.question(["docs"], [".md"], [["seldom"], ["heard", "seen"]]).written()

TESTS = {
    "test/test_shapes.py": {
        "test_area": used(ran={SHAPES: ["area"]}),
        "test_half": used(ran={SHAPES: ["half"], SIZES: ["shrink"]}, read=["data/scale.txt"]),
        "test_edge": used(ran={SHAPES: ["edge"]}),
        "test_count": used(ran={SHAPES: ["count"]}),
        "test_square": used(ran={SHAPES: ["square"]}),
        "test_sharp": used(ran={SHAPES: ["square"], "src/kiro_crew/corners.py": ["sharp"]}),
        "test_sharp_other": used(ran={"src/kiro_crew/corners.py": ["sharp"]}),
        "test_members": used(members={SHAPES: ["Square"]}),
        "test_help": used(ran={"src/kiro_crew/helps.py": ["text"]}),
        "test_lift": used(ran={"src/kiro_crew/user.py": ["lift"]}),
        "test_girth": used(ran={"src/kiro_crew/user.py": ["girth"]}),
        "test_pair": used(ran={"src/kiro_crew/pairs.py": ["pair"]}),
        "test_level": used(ran={"src/kiro_crew/levels.py": ["level"]}),
    },
    "test/test_pack.py": {
        "test_deep": used(
            ran={"test/test_pack.py": ["test_deep"], "src/kiro_crew/user.py": ["use"]}
        ),
        "test_only_elsewhere": used(skipped=True),
    },
    "test/test_clock.py": {
        "test_now": used(
            ran={"test/test_clock.py": ["test_now"], "src/kiro_crew/clock.py": ["now"]}
        )
    },
    "test/test_files.py": {
        "test_guide": used(read=["docs/guide.md"]),
        "test_docs": used(listed=["docs"], ran={"test/test_files.py": ["test_docs"]}),
        "test_tracked": used(programs=["git file list"]),
        "test_names": used(read=["test/names.json"]),
        "test_script": used(programs=["other program in scripts"]),
        "test_whether": used(probed=["docs/guide.md", "docs/later"]),
        "TestFolders::test_deep_down": used(
            ran={"test/test_files.py": ["TestFolders.test_deep_down"]}
        ),
    },
    "test/test_always.py": {"test_broken": used(usable=False), "test_beside": used()},
    "test/test_state.py": {
        "test_history": used(programs=["git content"]),
        "test_unseen": used(programs=["untraced python"]),
        "test_plain": used(),
    },
    "test/test_guards.py": {
        "test_words": used(asked=[SELDOM], imported=["src/kiro_crew/loaded.py"]),
        "test_no_words": used(imported=["src/kiro_crew/loaded.py"]),
    },
    "test/test_looks.py": {
        "test_members": used(
            ran={"test/test_looks.py": ["test_members"], "test/looking.py": ["members"]}
        ),
        "test_signature": used(ran={"test/test_looks.py": ["test_signature"]}),
        "test_runs": used(ran={"test/test_looks.py": ["test_runs"]}),
        "test_names": used(ran={"src/kiro_crew/inventory.py": ["names"]}),
    },
    "src/kiro_crew/pack/test_inner.py": {
        "test_inner": Used(),
        "test_side": Used(ran={"src/kiro_crew/pack/conftest.py": ["side"]}),
    },
    "src/kiro_crew/bare/test_bare.py": {"test_bare": Used()},
}
IMPORTS = {SHAPES: [("AREA =", "ran", SIZES, "grow")]}


class Small:
    """That repository below *folder*, its record, and the commit both are of."""

    def __init__(self, folder: Path) -> None:
        self.project = Project(folder / "repository")
        self.base = self.project.commit(FILES)
        self.record = self.project.record(folder / "record.zip", TESTS, IMPORTS)


def edit(path: str, old: str, new: str) -> dict[str, str | None]:
    assert FILES[path].count(old) == 1
    return {path: FILES[path].replace(old, new)}
