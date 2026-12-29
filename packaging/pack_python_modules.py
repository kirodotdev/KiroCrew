"""Put the Python modules of a finished Windows backend tree into two archives.

    <tree's python> -B -I packaging/pack_python_modules.py --root <tree>

``kiro_crew.packed_modules`` says what the archives are and why. This decides which modules
go into them. The rule is that a module stays a file when anything could want it as one:

* it uses ``__file__``: it reads, runs or names something beside itself, often itself;
* its file name is written in a string somewhere (``"opt2_fill.py"``), as a program that is
  run, read or stamped by path is named;
* other code asks a module for its ``__file__``;
* it lies in a folder whose files are listed (:data:`KEPT_FOLDERS`, and any folder of an
  installed package with a module that lists folders);
* it is no module of a package: a skill's script, an app's backend;
* its package brings a program for other interpreters (:func:`_starts_its_package`).

The last rule is about who runs the module. An interpreter knows of the archives when it has
this ``site-packages`` as its own, or imports ``kiro_crew``. One that is only handed a path
into the tree sees files alone. Of this package only single programs are handed over, and the
rules above keep those. ``pip --python <another>`` hands over all of ``pip``.

A file more in the tree costs about one millisecond of an install; a file that is missed
costs a feature. So a doubtful one stays.

The bytecode ``packaging/precompile_windows.py`` made goes in beside each source. The rest
is compiled at its first import and cached where it always was.

A tree is packed once: a second run stops and changes nothing. Everything after this step
works on the packed tree, the traced gateway start of
``packaging/build_boot_image.py`` included: a tree that does not start packed fails its
build.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import marshal
import os
import py_compile
import re
import shutil
import subprocess
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE = "kiro_crew"
PTH = "00-kirocrew-packed-modules.pth"
LOADER = "_kirocrew_packed"

#: Folders of this package, relative to it, that stay as they are, and what needs that.
KEPT_FOLDERS = {
    "_vendor": "loaded from a sys.path entry of its own, beside its libraries",
    "agent_sdk/gate_extensions": "handed to another harness's interpreter by path",
    "apps/builtins": "an app's code, started by path",
    "builtin_skills": "scripts the agent runs and reads",
    "builtin_workflows": "listed and read as files",
    "crew_image": "the build context of a container image",
    "mcp_tools/catalog": "listed by mcp_listing_relay",
    "mcp_tools/control_parts": "listed by mcp_listing_relay",
    "mcp_tools/spawn_parts": "listed by mcp_listing_relay",
    "security": "listed and read by memory_graph_redact and dashboard.display_battery",
    "testing": "stand-ins that a check starts by path",
}
#: Modules of this package that name other modules' files and open none of them.
NAMES_ONLY = re.compile(r"security_posture\w*\.py|redaction_seams\.py")

#: What an interpreter imports before it knows of the archives.
_FIRST = tuple(f"{PACKAGE}/{name}.py" for name in ("__init__", "mcp_light_wait", "packed_modules"))
_FILE_NAME = re.compile(r"[\w./-]+\.py")
_LISTING = frozenset({"listdir", "scandir", "glob", "iglob", "rglob", "iterdir", "walk"})
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)


@dataclass
class Module:
    """One ``.py`` of ``site-packages``."""

    path: Path
    relative: str  # with forward slashes
    source: bytes
    uses_file: bool = False
    lists: bool = False
    why: str = ""  # why it stays a file, "" when it is packed


@dataclass
class Facts:
    """What the sources say about each other."""

    named: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    asked: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))


def _docstrings(tree: ast.AST) -> set[int]:
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, owners) and node.body and isinstance(node.body[0], ast.Expr)
    }


def _top(relative: str) -> str:
    return relative.split("/", 1)[0]


def _read(module: Module, facts: Facts) -> None:
    """Note what *module* does with files, its own and others'."""
    tree = ast.parse(module.source)
    docs = _docstrings(tree)
    top = _top(module.relative)
    given = {  # the names this module gives the modules it imports, and their own
        alias.asname: alias.name.rpartition(".")[2]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
        if alias.asname
    }
    silent = top == PACKAGE and NAMES_ONLY.fullmatch(module.path.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            name = node.value.replace("\\", "/")
            if id(node) not in docs and not silent and _FILE_NAME.fullmatch(name):
                facts.named[name.lstrip("./").rsplit("/", 1)[-1]].add(f"{top}:{name.lstrip('./')}")
        elif isinstance(node, ast.Name) and node.id in ("__file__", "__path__"):
            module.uses_file |= node.id == "__file__"
            module.lists |= node.id == "__path__" and top != PACKAGE
        elif isinstance(node, ast.Attribute):
            if node.attr == "__file__":
                owner = node.value
                name = getattr(owner, "attr", None) or getattr(owner, "id", None)
                if name:
                    facts.asked[given.get(name, name)].add(top)
            elif node.attr in _LISTING:
                module.lists |= True
    module.lists &= module.uses_file or b"__path__" in module.source


def _is_named(module: Module, facts: Facts) -> bool:
    leaf = module.path.name
    for entry in facts.named.get(leaf, ()):
        top, _, name = entry.partition(":")
        # A bare "__init__.py" is a question about any package, not the name of a file.
        if name == "__init__.py" or (top != PACKAGE and top != _top(module.relative)):
            continue
        if f"/{module.relative}".endswith(f"/{name}"):
            return True
    return False


def _is_asked(module: Module, facts: Facts) -> bool:
    is_package = module.path.name == "__init__.py"
    name = module.path.parent.name if is_package else module.path.stem
    askers = facts.asked.get(name, set())
    return PACKAGE in askers or _top(module.relative) in askers


def _in_a_package(module: Module, site: Path) -> bool:
    folder = module.path.parent
    while folder != site:
        if not folder.name.isidentifier() or not (folder / "__init__.py").is_file():
            return False
        folder = folder.parent
    return True


def _has_a_twin(path: Path) -> bool:
    """Whether another file or folder answers to the module's name too: then the order in
    which Python looks decides, and only files keep that order."""
    if path.name == "__init__.py":
        beside, name = path.parent.parent, path.parent.name
        return (beside / f"{name}.py").exists() or any(beside.glob(f"{name}.*.pyd"))
    return (path.parent / path.stem).is_dir() or any(path.parent.glob(f"{path.stem}.*pyd"))


def _starts_its_package(module: Module) -> bool:
    """Whether *module* is a program that loads its own package from where it lies, as
    ``pip/__pip-runner__.py`` does: its name is none that an import could spell, so it is
    run by its path, by whichever interpreter that path is given to."""
    is_a_program = not module.path.stem.isidentifier() and "/" in module.relative
    return is_a_program and module.uses_file and _top(module.relative) != PACKAGE


def _under(relative: str, folders: Iterable[str]) -> bool:
    return any(relative.startswith(f"{folder}/") for folder in folders)


def before_the_image(python: Path) -> frozenset[str]:
    """The modules a gateway start has before its boot image serves any: they stay files
    beside their bytecode, so that ``kiro_crew.boot_prefetch`` reads them ahead of it."""
    program = (
        "import json, sys\n"
        "from kiro_crew import _bootstrap, boot_image\n"
        "_bootstrap.prepare_gateway_imports()\n"
        "json.dump(boot_image.modules_before_the_image(), sys.stdout)\n"
    )
    out = subprocess.run(
        [str(python), "-B", "-s", "-P", "-c", program],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        check=True,
        timeout=300,
    ).stdout
    return frozenset(json.loads(out))


def survey(site: Path, early: frozenset[str] = frozenset()) -> list[Module]:
    """Every module file below *site*, each with the reason it stays a file, or none."""
    facts, modules = Facts(), []
    for path in sorted(site.rglob("*.py")):
        module = Module(path, path.relative_to(site).as_posix(), path.read_bytes())
        modules.append(module)
        try:
            _read(module, facts)
        except (SyntaxError, ValueError, RecursionError):
            module.why = "does not parse"
    listed = {
        module.path.parent.relative_to(site).as_posix()
        for module in modules
        if module.lists and _top(module.relative) != PACKAGE
    }
    kept_here = tuple(f"{PACKAGE}/{folder}" for folder in KEPT_FOLDERS)
    handed_over = {_top(module.relative) for module in modules if _starts_its_package(module)}
    for module in modules:
        if module.why:
            continue
        relative = module.relative
        dotted = relative[: -len(".py")].removesuffix("/__init__").replace("/", ".")
        if _under(relative, kept_here):
            module.why = "in a folder that stays"
        elif relative.startswith(f"{PACKAGE}/") and not _in_a_package(module, site):
            module.why = "in no package"
        elif _top(relative) in handed_over:
            module.why = "in a package that another interpreter may run"
        elif dotted in early or relative in _FIRST:
            module.why = "loaded before the archives or the image"
        elif module.uses_file:
            module.why = "uses __file__"
        elif _is_named(module, facts):
            module.why = "named as a file"
        elif _is_asked(module, facts):
            module.why = "asked for its __file__"
        elif "." in listed and "/" not in relative or _under(relative, listed - {"."}):
            module.why = "in a folder that is listed"
        elif _has_a_twin(module.path):
            module.why = "shares its name"
    return modules


def _cache(path: Path) -> Path:
    return Path(importlib.util.cache_from_source(str(path)))


def _shipped_code(path: Path) -> bytes:
    """The code of *path* that ``precompile_windows.py`` made, or nothing. Only bytecode
    that is used without a look at its source may lie in an archive."""
    try:
        raw = _cache(path).read_bytes()
    except OSError:
        return b""
    unchecked = raw[:4] == importlib.util.MAGIC_NUMBER and raw[4:8] == b"\x01\0\0\0"
    return (
        raw[16:]
        if unchecked and raw[8:16] == importlib.util.source_hash(path.read_bytes())
        else b""
    )


def write_archive(stem: Path, site: Path, modules: list[Module]) -> int:
    """Write ``<stem>.zip`` and ``<stem>.idx`` for *modules*; return the zip's size."""
    from kiro_crew import packed_modules

    folders: dict[str, dict[str, tuple[bool, int, int, int, int, int]]] = defaultdict(dict)
    zipped = stem.with_name(f"{stem.name}.zip")
    with zipfile.ZipFile(zipped, "w", zipfile.ZIP_STORED) as archive:

        def add(name: str, data: bytes) -> int:
            """Store *data* and return where in the file it begins."""
            entry = zipfile.ZipInfo(name, _ZIP_TIME)
            entry.create_system = 0
            archive.writestr(entry, data)
            return archive.fp.tell() - len(data)  # type: ignore[union-attr]

        for module in modules:
            relative = Path(module.relative)
            is_package = relative.name == "__init__.py"
            folder = relative.parent.parent if is_package else relative.parent
            name = relative.parent.name if is_package else relative.stem
            row = [add(module.relative, module.source), len(module.source)]
            code = _shipped_code(module.path)
            # In the form Python has always imported from a zip: name.pyc beside name.py.
            header = (
                importlib.util.MAGIC_NUMBER
                + b"\x01\0\0\0"
                + importlib.util.source_hash(module.source)
            )
            row += [add(f"{module.relative}c", header + code) + 16, len(code)] if code else [0, 0]
            key = os.path.normcase(str(folder))
            crc = zlib.crc32(module.source)
            folders["" if key == "." else key][name] = (is_package, *row, crc)  # type: ignore[assignment]
    for key in list(folders):  # a folder that only leads to others is one of a namespace
        while key:
            key = os.path.dirname(key)
            folders.setdefault(key, {})
    places, tables = {}, b""
    for key in sorted(folders):
        # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
        table = marshal.dumps(folders[key])
        places[key] = (len(tables), len(table))
        tables += table
    size = zipped.stat().st_size
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
    header = marshal.dumps({"python": importlib.util.MAGIC_NUMBER, "size": size, "folders": places})
    index = packed_modules.MAGIC + len(header).to_bytes(4, "little") + header + tables
    stem.with_name(f"{stem.name}.idx").write_bytes(index)
    return size


def _folders_of_pth_files(site: Path) -> Iterator[Path]:
    """The folders a ``.pth`` file puts on the path. Python takes only one that exists."""
    for pth in site.glob("*.pth"):
        for line in pth.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "import ", "import\t")):
                yield site / line


def _drop_empty_folders(site: Path) -> None:
    for folder, _names, _files in os.walk(site, topdown=False):
        if not os.listdir(folder) and folder != str(site):
            os.rmdir(folder)


def pack(root: Path, early: frozenset[str]) -> Counter[str]:
    """Pack the tree below *root*; return how many modules stay files, by reason."""
    from kiro_crew import packed_modules

    site = root / "Lib" / "site-packages"
    for stem in packed_modules.ARCHIVES.values():
        # What is left of a packed tree would go into an archive that replaces the full one.
        if (site / f"{stem}.zip").exists():
            raise SystemExit(f"ERROR: {root} is packed already ({stem}.zip): build it again first")
    modules = survey(site, early)
    going = [module for module in modules if not module.why]
    wanted = [folder for folder in _folders_of_pth_files(site) if folder.is_dir()]
    parts = {PACKAGE: [m for m in going if _top(m.relative) == PACKAGE]}
    parts[""] = [m for m in going if _top(m.relative) != PACKAGE]
    for package, stem in packed_modules.ARCHIVES.items():
        size = write_archive(site / stem, site, parts[package])
        print(f"{stem}.zip: {len(parts[package])} modules, {size / 1e6:.0f} MB")
    for module in going:
        _cache(module.path).unlink(missing_ok=True)
        module.path.unlink()
    _drop_empty_folders(site)
    for folder in wanted:
        folder.mkdir(parents=True, exist_ok=True)
        if not any(folder.iterdir()):  # an installer creates no empty folder
            (folder / "packed.txt").write_text("The modules of this folder are packed.\n")
    loader = site / f"{LOADER}.py"
    shutil.copyfile(packed_modules.__file__, loader)
    for path in (loader, site / PACKAGE / "packed_modules.py"):
        # Every Python the app starts runs the first one, also where no cache can be written.
        py_compile.compile(
            str(path),
            dfile=path.relative_to(root).as_posix(),
            doraise=True,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
    # ``sitedir`` is the folder this file lies in, by the name the interpreter has for it.
    (site / PTH).write_text(f"import {LOADER} as _p; _p.install(sitedir)\n", encoding="utf-8")
    print(f"{len(modules) - len(going)} of {len(modules)} modules stay files")
    return Counter(module.why for module in modules if module.why)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, required=True, help="the backend tree")
    parser.add_argument(
        "--list", action="store_true", help="change nothing; say what would stay, and why"
    )
    args = parser.parse_args(argv)
    root = args.root.resolve(strict=True)
    early = before_the_image(root / "python.exe") if (root / "python.exe").exists() else frozenset()
    if args.list:
        for module in survey(root / "Lib" / "site-packages", early):
            print(f"{module.why or 'packed'}\t{module.relative}")
        return 0
    for why, count in pack(root, early).most_common():
        print(f"    {count:5d} {why}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
