"""The Windows desktop build packs most Python modules into two archives.

``packaging/pack_python_modules.py`` decides which ones and writes them,
:mod:`kiro_crew.packed_modules` imports from them. A packed module has to be the module it
was as a file, and one that anything opens by path has to stay a file. Each test packs a
small tree of its own and looks at it with a fresh interpreter, as the app starts one.
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import json
import linecache
import os
import pkgutil
import py_compile
import re
import shutil
import subprocess
import sys
import traceback
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

import kiro_crew
from kiro_crew import code_fingerprint, docstring_drop, packed_modules
from kiro_crew.testing.wait import default_timeout

ROOT = Path(__file__).resolve().parents[1]

# The children of this module start on one worker, one after another (D8).
pytestmark = pytest.mark.xdist_group(name="pack_python_modules_children")


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "packaging" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses looks a class's module up
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module


PACKER = _script("pack_python_modules")

FILES = {
    # an installed package: plain modules, a data file, an own folder of modules, a failure
    "pkg/__init__.py": '"""Package text."""\nfrom pkg.deep.leaf import VALUE\n',
    "pkg/plain.py": "def answer():\n    # a remark\n    return 42\n",
    "pkg/deep/__init__.py": "",
    "pkg/deep/leaf.py": "from ..plain import answer\nVALUE = answer()\n",
    "pkg/fails.py": "def fail():\n    raise ValueError('here')  # the line itself\n",
    "pkg/data.txt": "a data file\n",
    "pkg/moved.py": (
        "from pkg.fails import fail\n\n\ndef home():\n    return 1\n\n\n"
        "# line 8\n# line 9\n\nfail.__module__ = __name__\n"
    ),
    "pkg/here.py": "import os\nHERE = os.path.dirname(__file__)\n",
    "pkg/runs.py": "import sys\nPROGRAM = 'child_program.py'\n",
    "pkg/child_program.py": "print('a program')\n",
    "pkg/asks.py": "from pkg import read_by_others as other\nWHERE = other.__file__\n",
    "pkg/read_by_others.py": "",
    # a package whose first part is a file, and the rest is not
    "half/__init__.py": "import os\nHERE = os.path.dirname(__file__)\n",
    "half/rest.py": "NAME = 'rest'\n",
    # a package that is also a program, for any interpreter that is given its path
    "handed/__init__.py": "",
    "handed/inner.py": "NAME = 'inner'\n",
    "handed/__runs-it__.py": (
        "import os, sys\nsys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n"
        "from handed.inner import NAME\nprint(NAME)\n"
    ),
    # a package that lists its own folder
    "lister/__init__.py": "import os\nNAMES = os.listdir(os.path.dirname(__file__))\n",
    "lister/one.py": "",
    # parts of a namespace package, one of them with no file that stays
    "space/first/__init__.py": "NAME = 'first'\n",
    # single modules, one beside a folder of its name
    "alone.py": "NAME = 'alone'\n",
    "twin.py": "NAME = 'module'\n",
    "twin/readme.txt": "",
    "broken.py": "def (:\n",
    # this package
    "kiro_crew/__init__.py": "",
    "kiro_crew/packed_modules.py": Path(packed_modules.__file__).read_text(encoding="utf-8"),
    "kiro_crew/mcp_light_wait.py": "",
    "kiro_crew/worker.py": "NAME = 'worker'\n",
    "kiro_crew/security/__init__.py": "",
    "kiro_crew/security/rules.py": "",
    "kiro_crew/scripts/tool.py": "",
}


class Tree:
    """A backend tree of its own with :data:`FILES` as its installed packages."""

    def __init__(self, root: Path, files: dict[str, str]) -> None:
        self.root = root
        self.site = root / "Lib" / "site-packages"
        for relative, text in files.items():
            self.write(relative, text)

    def write(self, relative: str, text: str) -> Path:
        path = self.site / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")  # the same bytes on every system
        return path

    def pack(self) -> None:
        PACKER.pack(self.root, frozenset())

    def packed(self) -> set[str]:
        names = set()
        for stem in packed_modules.ARCHIVES.values():
            with zipfile.ZipFile(self.site / f"{stem}.zip") as archive:
                names |= {n for n in archive.namelist() if n.endswith(".py")}
        return names

    def python(self, program: str, *arguments: str, site: Path | None = None):
        """What *program* prints as JSON, run by an interpreter that has this tree's
        ``site-packages`` as its own."""
        start = f"import sys, site; site.addsitedir({str(site or self.site)!r})\n" "import json\n"
        done = subprocess.run(
            # -S: the environment of the tests has packages of its own.
            [sys.executable, "-I", "-S", *arguments, "-c", start + program],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
            cwd=self.root,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)


@pytest.fixture
def tree(tmp_path: Path) -> Tree:
    return Tree(tmp_path, FILES)


def test_what_something_opens_as_a_file_stays_one(tree: Tree) -> None:
    tree.pack()
    stays = {p.relative_to(tree.site).as_posix() for p in tree.site.rglob("*.py")}
    assert stays == {
        "_kirocrew_packed.py",
        "broken.py",  # does not parse: as before, the import says so
        "half/__init__.py",  # uses __file__
        "handed/__init__.py",  # another interpreter may run this package
        "handed/__runs-it__.py",
        "handed/inner.py",
        "kiro_crew/__init__.py",  # what an interpreter without the .pth file imports first
        "kiro_crew/mcp_light_wait.py",
        "kiro_crew/packed_modules.py",  # reads the archives
        "kiro_crew/scripts/tool.py",  # in no package: a program
        "kiro_crew/security/__init__.py",  # a folder that is listed
        "kiro_crew/security/rules.py",
        "lister/__init__.py",  # lists its own folder
        "lister/one.py",
        "pkg/child_program.py",  # named as a file
        "pkg/here.py",  # uses __file__
        "pkg/read_by_others.py",  # asked for its __file__
        "twin.py",  # shares its name with a folder
    }
    assert not tree.packed() & stays
    assert tree.packed() | stays == {f for f in FILES if f.endswith(".py")} | {
        "_kirocrew_packed.py"
    }
    assert (tree.site / "pkg" / "data.txt").exists()


def test_a_packed_module_is_the_module_it_was(tree: Tree) -> None:
    look = """
import importlib, importlib.resources, inspect, linecache, pkgutil, traceback
import pkg, pkg.plain, pkg.deep.leaf, pkg.fails, pkg.moved, alone, space.first, twin
def lines_of(function):
    try: function()
    except ValueError: return traceback.format_exc()
out = {
    "moved": inspect.getsource(pkg.moved.fail),  # first: a line read once is remembered
    "file": [m.__file__ for m in (pkg, pkg.plain, pkg.deep.leaf, alone, space.first)],
    "path": [list(pkg.__path__), list(pkg.deep.__path__), list(space.__path__)],
    "text": [pkg.__doc__, pkg.VALUE, alone.NAME, space.first.NAME, twin.NAME],
    "source": inspect.getsource(pkg.plain) + inspect.getsource(pkg.plain.answer),
    "names": [[m.name, m.ispkg] for m in pkgutil.iter_modules(pkg.__path__)],
    "walked": sorted(m.name for m in pkgutil.walk_packages(pkg.__path__, "pkg.")),
    "data": importlib.resources.files("pkg").joinpath("data.txt").read_text(),
    "loader": pkgutil.get_data("pkg", "data.txt").decode(),
    "traceback": lines_of(pkg.fails.fail),
    "spec": [pkg.__spec__.has_location, pkg.plain.__spec__.submodule_search_locations],
    "again": importlib.reload(pkg.plain).answer(),
}
json.dump(out, sys.stdout)
"""
    before = tree.python(look)
    tree.pack()
    assert "pkg/plain.py" in tree.packed()
    assert tree.python(look) == before
    assert "the line itself" in before["traceback"] and "raise ValueError" in before["moved"]


def test_an_error_nobody_caught_is_printed_with_its_lines(tree: Tree) -> None:
    program = (
        f"import site; site.addsitedir({str(tree.site)!r}); import pkg.fails; pkg.fails.fail()"
    )

    def printed() -> tuple[int, str]:
        done = subprocess.run(
            [sys.executable, "-I", "-S", "-c", program],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
            cwd=tree.root,
            check=False,
        )
        return done.returncode, done.stderr

    before = printed()
    tree.pack()
    assert printed() == before
    assert before[0] == 1 and "raise ValueError('here')  # the line itself" in before[1]


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell starts it without a stderr")
def test_an_error_nobody_caught_is_not_printed_to_stdout(tree: Tree) -> None:
    # A tool server answers there.
    tree.pack()
    program = (
        f"import site; site.addsitedir({str(tree.site)!r}); import pkg.fails; pkg.fails.fail()"
    )
    done = subprocess.run(
        ["sh", "-c", 'exec "$@" 2>&-', "sh", sys.executable, "-I", "-S", "-c", program],
        stdout=subprocess.PIPE,
        timeout=default_timeout(),
        cwd=tree.root,
        check=False,
    )
    assert (done.returncode, done.stdout) == (1, b"")


def test_a_child_that_never_loads_site_packages_modules_reads_no_archive(tree: Tree) -> None:
    # Every Python the app starts runs the .pth file.
    tree.pack()
    held = (
        "import _kirocrew_packed as p\n"
        "json.dump([len(opened) for _, opened in p._roots.values()], sys.stdout)"
    )
    assert tree.python(held) == [0]


def test_a_real_file_wins_over_the_packed_module(tree: Tree) -> None:
    tree.pack()
    tree.write("pkg/plain.py", "def answer():\n    return 'laid over'\n")
    tree.write("kiro_crew/worker.py", "NAME = 'laid over'\n")
    tree.write("pkg/added.py", "NAME = 'added'\n")
    look = "import pkg.added, kiro_crew.worker\njson.dump([pkg.VALUE, pkg.added.NAME, kiro_crew.worker.NAME], sys.stdout)"
    assert tree.python(look) == ["laid over", "added", "laid over"]


def _child(folder: Path, *argv: str) -> str:
    """What a bare interpreter prints, started in *folder*."""
    done = subprocess.run(
        [sys.executable, "-I", "-S", *argv],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=folder,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_a_package_that_another_interpreter_runs_stays_whole(tree: Tree) -> None:
    # That one has other packages than this folder's, so it reads no .pth file of it.
    tree.pack()
    assert _child(tree.root, str(tree.site / "handed" / "__runs-it__.py")).strip() == "inner"


def test_pip_installs_into_another_environment(tmp_path: Path) -> None:
    """``pip --python`` starts its own files with the other environment's interpreter. The
    browser that Settings installs comes this way (``browser_harness/install.py``)."""
    pip = pytest.importorskip("pip")
    tree = Tree(tmp_path / "tree", {f: t for f, t in FILES.items() if f.startswith("kiro_crew/")})
    ours = Path(pip.__file__).parent
    shutil.copytree(ours, tree.site / "pip", ignore=shutil.ignore_patterns("__pycache__"))
    tree.pack()
    other = tmp_path / "other"
    _child(tmp_path, "-m", "venv", "--without-pip", str(other))
    python = other / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    said = _child(
        tmp_path,
        "-c",
        f"import sys, site; site.addsitedir({str(tree.site)!r}); import runpy\n"
        f"sys.argv = ['pip', '--python', {str(python)!r}, '--version']\n"
        "runpy.run_module('pip', run_name='__main__')",
    )
    assert said.startswith(f"pip {pip.__version__} from {tree.site / 'pip'}")


def test_the_modules_are_found_under_each_name_of_the_folder(tree: Tree, tmp_path: Path) -> None:
    """The app's folder is a link, and ``PYTHONPATH`` names what it leads to, first."""
    tree.pack()
    link = tmp_path / "link"
    try:
        link.symlink_to(tree.root / "Lib", target_is_directory=True)
    except OSError:  # Windows, without the right to make one
        pytest.skip("this account can make no folder link")
    look = (
        f"import json, sys, site; sys.path.insert(0, {str(tree.site)!r})\n"
        f"site.addsitedir({str(link / 'site-packages')!r})\n"
        "import half.rest, kiro_crew.worker\n"
        "json.dump([half.HERE, half.rest.NAME, half.rest.__file__], sys.stdout)"
    )
    here = tree.site / "half"
    assert json.loads(_child(tree.root, "-c", look)) == [str(here), "rest", str(here / "rest.py")]


def test_the_archives_are_opened_by_the_name_the_folder_has(tree: Tree) -> None:
    """Windows compares names without their case, but a folder there can be set to tell upper
    from lower case. Here every folder does, and only the comparing is Windows'."""
    tree.pack()
    look = (
        "import json, os, sys; os.path.normcase = str.lower\n"
        f"import site; site.addsitedir({str(tree.site)!r})\n"
        "import kiro_crew.worker, pkg\n"
        "json.dump([kiro_crew.worker.__file__, pkg.VALUE], sys.stdout)"
    )
    assert str(tree.site) != str(tree.site).lower()
    worker = str(tree.site / "kiro_crew" / "worker.py")
    assert json.loads(_child(tree.root, "-c", look)) == [worker, 42]


def test_pkg_resources_still_finds_the_installed_packages(tree: Tree) -> None:
    """An app may bring setuptools before 82, whose ``pkg_resources`` knows a finder by its
    class. ``pip`` carries a copy."""
    copy = pytest.importorskip("pip._vendor.pkg_resources")
    tree.write("pkg-1.0.dist-info/METADATA", "Metadata-Version: 2.1\nName: pkg\nVersion: 1.0\n")
    look = f"""
sys.path.append({str(Path(copy.__file__).parents[3])!r})
from pip._vendor import pkg_resources
found = pkg_resources.WorkingSet([sys.path[-2]])
import pkg
json.dump([[d.project_name, d.version] for d in found] + [
    pkg_resources.resource_string("pkg", "data.txt").decode().strip()
], sys.stdout)
"""
    before = tree.python(look)
    tree.pack()
    assert tree.python(look) == before == [["pkg", "1.0"], "a data file"]


def test_shipped_bytecode_is_used_and_other_bytecode_is_cached_as_before(tree: Tree) -> None:
    shipped, stale = tree.site / "pkg" / "plain.py", tree.site / "alone.py"
    unchecked = py_compile.PycInvalidationMode.UNCHECKED_HASH
    py_compile.compile(str(shipped), dfile="x/plain.py", invalidation_mode=unchecked)
    # Bytecode that Python would check against its source has no place in an archive.
    py_compile.compile(str(stale))
    tree.pack()
    with zipfile.ZipFile(tree.site / "_kirocrew_packed.zip") as archive:
        assert {n for n in archive.namelist() if n.endswith(".pyc")} == {"pkg/plain.pyc"}
    look = """
import builtins, pkg.plain
real, compiled = builtins.compile, []
import alone, pkg.fails
json.dump([pkg.plain.answer.__code__.co_filename, pkg.fails.__cached__], sys.stdout)
"""
    filename, cached = tree.python(look)
    assert filename == str(tree.site / "pkg" / "plain.py")
    assert Path(cached).is_file() and not list(shipped.parent.glob("__pycache__/plain.*"))
    # What another archive's module left behind is not this one's.
    for path in [*tree.site.rglob("_*packed*.*")]:
        path.unlink()
    changed = {"pkg/fails.py": FILES["pkg/fails.py"].replace("here", "HERE")}
    Tree(tree.root, {**FILES, **changed}).pack()
    look = """
import pkg.fails
try: pkg.fails.fail()
except ValueError as exc: json.dump(str(exc), sys.stdout)
"""
    assert Path(cached).is_file()
    assert tree.python(look) == "HERE"


@pytest.mark.parametrize("damage", ["gone", "short", "index gone", "another format"])
def test_a_damaged_archive_is_no_archive(tree: Tree, damage: str) -> None:
    tree.pack()
    zipped, index = tree.site / "_kirocrew_packed.zip", tree.site / "_kirocrew_packed.idx"
    if damage == "gone":
        zipped.unlink()
    elif damage == "short":
        zipped.write_bytes(zipped.read_bytes()[:-10])
    elif damage == "index gone":
        index.unlink()
    else:
        index.write_bytes(b"X" + index.read_bytes()[1:])
    look = """
import kiro_crew.worker
try: import alone
except ImportError as exc: json.dump(type(exc).__name__, sys.stdout)
"""
    assert tree.python(look) == "ModuleNotFoundError"


@pytest.mark.parametrize("change", ["os.unlink(name)", "open(name, 'ab').write(b'more')"])
def test_an_archive_that_changes_while_it_is_used_fails_as_an_import(
    tree: Tree, change: str
) -> None:
    # A managed install may delete the folder of a version that still runs. Each module says
    # what is wrong: one that is only "not there" passes for an optional package.
    tree.pack()
    look = f"""
import importlib, os, pkg.plain
name = sys.path[-1] + "/_kirocrew_packed.zip"
{change}
said = []
for module in ("pkg.fails", "alone", "pkg.fails"):
    try: importlib.import_module(module)
    except ImportError as exc: said.append([exc.name, os.path.basename(exc.path), str(exc)[:12]])
json.dump(said, sys.stdout)
"""
    fails, alone = ["pkg.fails", "fails.py", "cannot read "], ["alone", "alone.py", "cannot read "]
    assert tree.python(look) == [fails, alone, fails]


@pytest.mark.parametrize("newer_has", ["another size", "the same size", "files"])
def test_a_name_that_leads_to_a_newer_version_gives_its_modules(
    tmp_path: Path, newer_has: str
) -> None:
    """A managed install has a folder for each version, and may lead the name this process
    knows its folder by to a newer one. The modules not loaded yet come from there."""
    many = {f"many/m{n:02}.py": f"N = {n}\n" for n in range(16)}
    files = {**FILES, **many, "many/__init__.py": "", "late.py": "NAME = 'late'\n"}
    changed = {
        "many/m15.py": "from many.added import N\n",  # beside modules that are loaded
        "many/added.py": "N = 'only in the newer one'\n",
        "late.py": "NAME = 'newer'\n",
        "alone.py": "NAME = 'newer'\nHERE = __file__\n",  # a file in the newer one
    }
    pad = 900

    def tree(name: str, changes: dict[str, str], pad: int) -> Tree:
        made = Tree(tmp_path / name, {**files, **changes, "pad.py": "#" * pad})
        if name != "newer" or newer_has != "files":
            made.pack()
        return made

    def size(of: Tree) -> int:
        return (of.site / "_kirocrew_packed.zip").stat().st_size

    older = tree("older", {}, pad)
    if newer_has == "the same size":  # but not the same places in it
        pad -= size(tree("probe", changed, pad)) - size(older)
    newer = tree("newer", changed, pad)
    if newer_has != "files":
        assert (size(newer) == size(older)) is (newer_has == "the same size")
        os.utime(newer.site / "_kirocrew_packed.zip", ns=(10**18, 10**18))
    for made in (older, newer):  # an unpacker can give every folder one time
        os.utime(made.site, ns=(10**18, 10**18))
    name = tmp_path / "current"
    try:
        name.symlink_to(older.root, target_is_directory=True)
    except OSError:  # Windows, without the right to make one
        pytest.skip("this account can make no folder link")
    look = f"""
import importlib, inspect, os, threading, many.m00
(os.rmdir if os.name == "nt" else os.unlink)({str(name)!r})
os.symlink({str(newer.root)!r}, {str(name)!r}, target_is_directory=True)
ready, got = threading.Barrier(15), []
def load(n):
    ready.wait(60)
    got.append([n, importlib.import_module(f"many.m{{n:02}}").N])
threads = [threading.Thread(target=load, args=(n,)) for n in range(1, 16)]
for thread in threads: thread.start()
for thread in threads: thread.join(60)
import alone, late
json.dump([sorted(got), late.NAME, inspect.getsource(late), alone.NAME], sys.stdout)
"""
    assert older.python(look, "-B", site=name / "Lib" / "site-packages") == [
        [*([n, n] for n in range(1, 15)), [15, "only in the newer one"]],
        "newer",
        "NAME = 'newer'\n",
        "newer",
    ]


def test_a_packed_tree_is_not_packed_again(tree: Tree) -> None:
    # What is left of it as files would replace the full archives.
    tree.pack()
    before = {path: path.read_bytes() for path in tree.root.rglob("*") if path.is_file()}
    with pytest.raises(SystemExit, match="is packed already"):
        tree.pack()
    assert before == {path: path.read_bytes() for path in tree.root.rglob("*") if path.is_file()}


def test_the_installer_misses_nothing_that_the_packing_adds(tree: Tree) -> None:
    # It lets one file in a thousand be missing, and thousands depend on each of these.
    def files() -> set[str]:
        found = (path for path in tree.site.rglob("*") if path.is_file())
        return {p.relative_to(tree.site).as_posix() for p in found if p.suffix != ".pyc"}

    before = files()
    tree.pack()
    script = (ROOT / "website/electron/scripts/payload-files.js").read_text(encoding="utf-8")
    named = re.findall(r"^  '([^']+)',$", script, re.MULTILINE)
    assert files() - before == {name for name in named if not name.startswith("botocore/")}


def test_no_archive_stays_open(tree: Tree) -> None:
    # Windows renames no folder with an open file in it, and an update renames this one.
    tree.pack()
    look = """
import os, pkg.plain, kiro_crew.worker
here = os.path.dirname(os.path.dirname(sys.path[-1]))
os.rename(os.path.join(here, "Lib"), os.path.join(here, "Lib2"))
held = []
if os.path.isdir("/proc/self/fd"):
    for n in os.listdir("/proc/self/fd"):
        try: held.append(os.readlink(f"/proc/self/fd/{n}"))
        except OSError: pass
json.dump([p for p in held if "packed" in p], sys.stdout)
"""
    assert tree.python(look) == []


def _first_lines_of_the_package() -> str:
    start = (ROOT / "src" / "kiro_crew" / "__init__.py").read_text(encoding="utf-8")
    first = start[: start.index("# A stdio MCP server its gateway lists for")]
    assert "packed_modules" in first
    return first


def test_what_the_package_needs_before_it_knows_of_the_archives_stays_a_file() -> None:
    before = _first_lines_of_the_package().split("from kiro_crew import packed_modules")[0]
    needed = re.findall(r"from kiro_crew\.(\w+) import", before)
    assert needed == ["mcp_light_wait"]
    assert {f"kiro_crew/{name}.py" for name in needed} < set(PACKER._FIRST)


def test_an_interpreter_that_only_has_the_folder_on_its_path_finds_the_modules(
    tree: Tree,
) -> None:
    # Then no .pth file runs, and the package tells the interpreter itself.
    tree.write("kiro_crew/__init__.py", _first_lines_of_the_package())
    tree.pack()
    look = (
        f"import json, sys; sys.path.insert(0, {str(tree.site)!r})\n"
        "import kiro_crew.worker, pkg\n"
        "json.dump([kiro_crew.worker.NAME, pkg.VALUE], sys.stdout)"
    )
    assert json.loads(_child(tree.root, "-c", look)) == ["worker", 42]


def test_what_every_python_of_the_app_runs_first_is_compiled(tree: Tree) -> None:
    # An install for all users can write no cache, and each start would compile it again.
    tree.pack()
    for path in (tree.site / "_kirocrew_packed.py", tree.site / "kiro_crew/packed_modules.py"):
        raw = Path(importlib.util.cache_from_source(str(path))).read_bytes()
        assert raw[:8] == importlib.util.MAGIC_NUMBER + b"\x01\0\0\0"
        assert raw[8:16] == importlib.util.source_hash(path.read_bytes())


def test_a_packed_module_drops_its_docstrings_as_a_file_does(tree: Tree) -> None:
    # Also: the package asks the very module that the .pth file installed.
    tree.write("kiro_crew/__init__.py", _first_lines_of_the_package())
    source = Path(docstring_drop.__file__).read_text(encoding="utf-8")
    tree.write("kiro_crew/docstring_drop.py", source)
    tree.write("kiro_crew/worker.py", 'def work():\n    """Said of it."""\n    return 1\n')
    look = """
from kiro_crew import docstring_drop
docstring_drop.install()
import kiro_crew.worker as worker
json.dump([worker.work.__doc__, worker.work()], sys.stdout)
"""
    before = tree.python(look)
    tree.pack()
    assert "kiro_crew/worker.py" in tree.packed()
    assert tree.python(look) == before


def test_another_archive_is_other_code(tree: Tree) -> None:
    # The gateway takes a tool server of another version down by this.
    tree.pack()
    package, index = tree.site / "kiro_crew", tree.site / "kiro_crew" / "_packed_modules.idx"
    for path in package.rglob("*"):
        os.utime(path, ns=(10**18, 10**18))
    before = code_fingerprint._mtime_fingerprint(package)
    os.utime(index, ns=(10**18 + 10**9, 10**18 + 10**9))
    assert code_fingerprint._mtime_fingerprint(package) != before


def test_a_folder_of_a_pth_file_is_still_there(tree: Tree) -> None:
    # Python puts only an existing folder on the path, and an installer creates no empty one.
    tree.write("extra/lib/of_the_folder.py", "NAME = 'found'\n")
    tree.write("zz.pth", "extra/lib\n")
    tree.pack()
    assert "extra/lib/of_the_folder.py" in tree.packed()
    look = "import of_the_folder; json.dump(of_the_folder.NAME, sys.stdout)"
    assert tree.python(look) == "found"
    assert [p for p in (tree.site / "extra" / "lib").iterdir() if p.is_file()]


def test_the_same_tree_gives_the_same_archives(tmp_path: Path) -> None:
    # An update downloads what changed.
    made = []
    for name in ("one", "two"):
        tree = Tree(tmp_path / name, FILES)
        tree.pack()
        made.append(
            [(tree.site / f"{s}.zip").read_bytes() for s in packed_modules.ARCHIVES.values()]
        )
    assert made[0] == made[1]


#: Modules of this package that go through a folder's ``.py`` files themselves, and how the
#: packed layout answers them. An addition needs either a line in ``KEPT_FOLDERS`` or a
#: reader that asks ``packed_modules``.
LISTERS = {
    "apps/bridges_mcp.py": "an app's own files",
    "apps/hooks_integration.py": "an app's own files",
    "apps/manifest_sections.py": "an app's own files",
    "approval_reading/analyzer.py": "a person's scripts",
    "code_fingerprint.py": "the newest file, and the archive counts as one",
    "cron_script_paths.py": "a person's scripts",
    "crewmate_bundle.py": "a person's scripts",
    "crewmate_bundle_export.py": "a person's scripts",
    "crewmate_carried.py": "a person's scripts",
    "dashboard/display_battery.py": "KEPT_FOLDERS",
    "mcp_listing_relay.py": "KEPT_FOLDERS",
    "memory_graph_redact.py": "KEPT_FOLDERS",
    "opt2_fill.py": "never runs in a desktop build (kirocrew_launcher)",
    "opt2_pycache.py": "never runs in a desktop build (kirocrew_launcher)",
    "platform/wheel_engine.py": "a venv of its own",
    "skills_builtin_provenance.py": "KEPT_FOLDERS",
    "skills_script_validator.py": "a skill's own files",
    "workflows/library.py": "KEPT_FOLDERS",
}


def test_every_module_that_lists_python_files_is_known() -> None:
    package = Path(kiro_crew.__file__).parent
    pattern = re.compile(r"""glob\(\s*f?["'][^"']*\.py["']|endswith\(\s*\(?["']\.py["']""")
    kept = tuple(PACKER.KEPT_FOLDERS)
    found = {
        relative
        for path in package.rglob("*.py")
        if not (relative := path.relative_to(package).as_posix()).startswith(kept)
        and "tests_fixtures" not in relative
        and pattern.search(path.read_text(encoding="utf-8"))
        and relative not in ("packed_modules.py", "boot_image.py", "pycache_gc.py")
    }
    assert found - set(LISTERS) == set(), "each reads files that a desktop build may pack"


def test_the_folders_that_stay_exist_and_are_no_wider_than_they_say() -> None:
    package = Path(kiro_crew.__file__).parent
    assert [f for f in PACKER.KEPT_FOLDERS if not (package / f).is_dir()] == []


def test_a_name_table_opens_no_file() -> None:
    # Their entries name most modules of the package, and would keep them all.
    package = Path(kiro_crew.__file__).parent
    tables = [p for p in package.glob("*.py") if PACKER.NAMES_ONLY.fullmatch(p.name)]
    assert len(tables) >= 2
    for path in tables:
        calls = {
            getattr(node.func, "attr", getattr(node.func, "id", ""))
            for node in ast.walk(ast.parse(path.read_bytes()))
            if isinstance(node, ast.Call)
        }
        assert not calls & {"open", "read_text", "read_bytes", "stat", "exists"}, path.name


def _shell_function(script: str, name: str) -> str:
    text = (ROOT / "packaging" / script).read_text(encoding="utf-8")
    start = text.index(f"\n{name}() {{")
    return text[start : text.index("\n}\n", start)]


def test_every_windows_payload_is_packed_before_its_image_is_made() -> None:
    finish = _shell_function("desktop-bytecode.sh", "finish_windows_backend")
    order = [
        "prune_unread_package_files ",
        "pack_botocore_data ",
        "precompile_windows.py",
        "pack_python_modules ",
        "build_boot_image ",
        "check_windows_path_budget.py",
    ]
    places = [finish.index(step) for step in order]
    assert places == sorted(places)
    windows = _shell_function("build-desktop.sh", "build_backend_windows")
    done = windows.index('  finish_windows_backend "$out"\n')
    assert done < windows.index("local_voice_runtime_gate "), "the voice check runs what ships"
    posix = _shell_function("build-desktop.sh", "build_backend")
    assert "finish_windows_backend" not in posix and "pack_python_modules" not in posix


def test_a_pull_request_installs_a_tree_finished_by_the_release_steps() -> None:
    """Steps of its own would let the two trees differ, and what breaks only the packed one
    would show in the release build first."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8"))
    steps = workflow["jobs"]["build-windows-installer"]["steps"]
    runs = [step.get("run", "") for step in steps]
    (finish,) = [run for run in runs if "finish_windows_backend" in run]
    assert ". packaging/desktop-bytecode.sh\n" in finish and "OS=windows\n" in finish
    twins = 'drop_precompressed_dist "$out/Lib/site-packages/kiro_crew/static/dist"\n'
    assert finish.index(twins) < finish.index('finish_windows_backend "$out"\n')
    (assemble,) = [run for run in runs if "pip install" in run]
    assert "[voice-aws]" in assemble, "without botocore one of the steps has nothing to do"
    for own in ("precompile", "pack_", "boot_image", "python_notices", "__pycache__"):
        assert own not in assemble, own
    installer = next(i for i, run in enumerate(runs) if "electron-builder --win" in run)
    assert runs.index(assemble) < runs.index(finish) < installer


def test_the_archives_lie_where_their_trust_is() -> None:
    # The package's own folder is sealed for a sandboxed child; the packages beside it are
    # not, and were not before (sandbox_tiers.install_root_targets_for).
    assert packed_modules.ARCHIVES["kiro_crew"].startswith("kiro_crew" + os.sep)


# From here on this very process imports from a packed tree, as the gateway does.


@pytest.fixture
def served(tree: Tree, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tree]:
    """The packed tree on this process' own path. Everything the archives' module changes in
    the interpreter, and what was imported from the tree, is put back."""
    tree.write("pkg/cut.py", "NAME = 'cut'")  # no newline at its end
    unchecked = py_compile.PycInvalidationMode.UNCHECKED_HASH
    py_compile.compile(str(tree.site / "pkg/plain.py"), invalidation_mode=unchecked)
    tree.pack()
    for name in ("path_hooks", "path_importer_cache"):
        monkeypatch.setattr(sys, name, getattr(sys, name).copy())
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
    monkeypatch.setattr(packed_modules, "_roots", {})
    monkeypatch.setattr(packed_modules, "_taught", False)
    monkeypatch.setattr(linecache, "updatecache", linecache.updatecache)
    monkeypatch.setattr(linecache, "cache", {})
    monkeypatch.syspath_prepend(str(tree.site))
    packed_modules.install(str(tree.site))
    ours = {name.split("/")[0].removesuffix(".py") for name in FILES} - {"kiro_crew"}
    assert not ours & set(sys.modules)
    yield tree
    for name in [name for name in sys.modules if name.partition(".")[0] in ours]:
        del sys.modules[name]  # flake-ok: this fixture's own throwaway packages


def test_this_process_imports_what_the_archives_hold(served: Tree) -> None:
    leaf, plain = (importlib.import_module(f"pkg.{name}") for name in ("deep.leaf", "plain"))
    pkg, first = sys.modules["pkg"], importlib.import_module("space.first")
    site = served.site
    assert (leaf.VALUE, pkg.__doc__, first.NAME) == (42, "Package text.", "first")
    assert list(sys.modules["space"].__path__) == [str(site / "space")]
    # Its bytecode was shipped, and names the place the build took it from.
    assert plain.answer.__code__.co_filename == plain.__file__ == str(site / "pkg/plain.py")
    loader = plain.__spec__.loader
    assert type(loader) is packed_modules.PackedLoader
    text = FILES["pkg/plain.py"].encode()
    assert loader.get_data(plain.__file__) == text
    assert loader.path_stats(plain.__file__)["size"] == len(text)
    # A file of the package that is no module lies on the disk.
    beside = str(site / "pkg/data.txt")
    assert loader.get_data(beside) == b"a data file\n"
    assert loader.path_stats(beside)["size"] == len(b"a data file\n")
    names = {name: is_package for _, name, is_package in pkgutil.iter_modules(pkg.__path__)}
    assert names["deep"] and not names["plain"] and "here" in names, "packed ones and files"
    # A real file wins, also one that is new.
    served.write("pkg/added.py", "NAME = 'added'\n")
    importlib.invalidate_caches()
    assert importlib.import_module("pkg.added").NAME == "added"
    with pytest.raises(ModuleNotFoundError, match="pkg.nothing"):
        importlib.import_module("pkg.nothing")


def test_a_reader_asks_for_a_packed_module_by_its_path(served: Tree, tmp_path: Path) -> None:
    site = served.site
    assert packed_modules.in_use()
    worker = str(site / "kiro_crew/worker.py")
    assert packed_modules.source(worker) == FILES["kiro_crew/worker.py"].encode()
    assert packed_modules.stats(worker) is not None
    package = str(site / "pkg/deep/__init__.py")
    assert packed_modules.source(package) == b""
    # A package is no module of its name, a file is none of the archives', and other folders
    # and other kinds of files are none of theirs either.
    others = "pkg/deep.py", "pkg/here.py", "pkg/data.txt", "nowhere/at_all.py"
    for path in [*(str(site / name) for name in others), str(tmp_path / "elsewhere/x.py")]:
        assert packed_modules.source(path) is packed_modules.stats(path) is None, path
    assert sorted(packed_modules.packed_in(str(site / "pkg/deep"))) == ["leaf"]
    assert packed_modules.packed_in(str(tmp_path / "elsewhere")) == []
    archives = [Path(path) for path in packed_modules.archive_paths(str(site))]
    assert len(archives) == 2 and all(path.is_file() for path in archives)


def test_only_a_folder_of_the_archives_is_served(served: Tree, tmp_path: Path) -> None:
    for other in ("", str(tmp_path / "elsewhere"), str(served.site / "kiro_crew/scripts")):
        with pytest.raises(ImportError, match="no packed modules"):
            packed_modules._hook(other)
    roots = dict(packed_modules._roots)
    packed_modules.install(str(served.site))
    assert packed_modules._roots == roots, "told twice, known once"
    link = tmp_path / "link"
    try:
        link.symlink_to(served.site, target_is_directory=True)
    except OSError:  # Windows, without the right to make one
        pytest.skip("this account can make no folder link")
    sys.path.append(str(link))  # the fixture puts the list back
    finder = packed_modules._hook(str(link))
    assert finder.path == str(link) and len(packed_modules._roots) == 2
    assert finder.find_spec("alone").origin == str(link / "alone.py")


def test_an_error_nobody_caught_here_has_its_lines(
    served: Tree, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert sys.excepthook is packed_modules._uncaught
    moved = importlib.import_module("pkg.moved")
    with pytest.raises(ValueError) as caught:
        moved.fail()
    said = caught.type, caught.value, caught.tb
    packed_modules._uncaught(*said)
    assert "raise ValueError('here')  # the line itself" in capsys.readouterr().err
    # The lines of a file, and a source whose last line has no end, come as before.
    assert linecache.getline(__file__, 1).startswith('"""The Windows desktop build')
    assert linecache.getlines(str(served.site / "pkg/cut.py")) == ["NAME = 'cut'\n"]
    with monkeypatch.context() as patch:
        patch.setattr(traceback, "print_exception", lambda *_: 1 / 0)
        packed_modules._uncaught(*said)
        assert "ValueError: here" in capsys.readouterr().err, "the interpreter's own report"
        patch.setattr(sys, "stderr", None)
        packed_modules._uncaught(*said)
    assert capsys.readouterr() == ("", "")


def _replace_archives(served: Tree, newer: Tree) -> None:
    for path in newer.site.glob("_kirocrew_packed.*"):
        os.utime(path, ns=(10**18, 10**18))
        shutil.copy2(path, served.site / path.name)  # with its time


def test_this_process_follows_to_the_archive_that_is_there_now(
    served: Tree, tmp_path: Path
) -> None:
    plain = importlib.import_module("pkg.plain")
    changed = {"pkg/fails.py": "from pkg.added import NAME\n", "pkg/added.py": "NAME = 'newer'\n"}
    kept = {name: text for name, text in FILES.items() if name != "alone.py"}
    newer = Tree(tmp_path / "newer", {**kept, **changed})
    newer.pack()
    _replace_archives(served, newer)
    # The first read finds out, and what the newer one adds beside loaded modules is there.
    assert importlib.import_module("pkg.fails").NAME == "newer"
    assert packed_modules.source(str(served.site / "pkg/added.py")) == b"NAME = 'newer'\n"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("alone")
    # A loader from before goes there itself, and to a file that has taken the place.
    loader = plain.__spec__.loader
    assert loader.get_data(plain.__file__) == FILES["pkg/plain.py"].encode()
    served.write("pkg/plain.py", "def answer():\n    return 'a file'\n")
    assert loader.get_data(plain.__file__) == b"def answer():\n    return 'a file'\n"
    functions = [c for c in loader.get_code("pkg.plain").co_consts if inspect.iscode(c)]
    assert [function.co_consts[-1] for function in functions] == ["a file"]


def test_a_module_of_an_archive_that_is_broken_here_says_so(served: Tree, tmp_path: Path) -> None:
    importlib.import_module("pkg.plain")
    kept = {name: text for name, text in FILES.items() if name != "pkg/fails.py"}
    newer = Tree(tmp_path / "newer", kept)
    newer.pack()
    _replace_archives(served, newer)
    with pytest.raises(ImportError, match="cannot read pkg.fails from .*_kirocrew_packed.zip"):
        importlib.import_module("pkg.fails")  # the newer one lacks it
    (served.site / "_kirocrew_packed.zip").write_bytes(b"cut short")
    for _ in range(2):  # each time: "not there" would pass for an optional package
        with pytest.raises(ImportError, match="cannot read pkg.runs from .*_kirocrew_packed.zip"):
            importlib.import_module("pkg.runs")


def test_an_archive_opens_whole_or_not_at_all(served: Tree) -> None:
    stem = served.site / "_kirocrew_packed"
    archive = packed_modules.Archive.open(str(stem))
    assert archive is not None and archive.folder("no/such") is None
    assert archive.has_folder("pkg") and not archive.has_folder("no/such")
    rows = archive.folder("pkg") or {}
    assert archive.code(rows["cut"]) is None, "no bytecode was shipped"
    assert archive.source(rows["cut"]) == b"NAME = 'cut'"
    with pytest.raises(OSError, match="not the archive"):
        archive.read(Path(archive.path).stat().st_size - 1, 2)  # past its end
    index = stem.with_suffix(".idx").read_bytes()
    for broken in (b"X" + index[1:], index[:40], b""):
        stem.with_suffix(".idx").write_bytes(broken)
        assert packed_modules.Archive.open(str(stem)) is None
    stem.with_suffix(".idx").write_bytes(index)
    stem.with_suffix(".zip").write_bytes(b"cut short")
    assert packed_modules.Archive.open(str(stem)) is None
    stem.with_suffix(".zip").unlink()
    assert packed_modules.Archive.open(str(stem)) is None
