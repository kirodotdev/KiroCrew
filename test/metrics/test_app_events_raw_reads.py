"""The app-event drain's modules read the file system only through ``known_read``.

A read that fails must never pass for absent or empty in code that deletes files: an
existence check such as ``Path.exists()`` answers false for any error, and an
``except OSError`` that returns or sets an empty value (an empty container, or a tuple of
only those and ``None``) does the same by hand. Each such read in these modules goes
through :mod:`kiro_crew.metrics.known_read`, which says unknown. What it checks is those
shapes in the modules listed; a read that answers ``False`` by hand is the reviewer's to
catch, and ``apps/official_catalog.py`` (main's module, read here only through
``cached_entries``, whose failure answers no stamp) is not scanned.
"""

import ast
import errno
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "kiro_crew"

#: The modules the drain trusts a read from, and the one that owns those reads.
MODULES = (
    "metrics/app_events.py",
    "metrics/app_consent.py",
    "metrics/personal_app_ids.py",
    "apps/telemetry_block.py",
    "apps/store_origin.py",
)
OWNER = "metrics/known_read.py"

#: The held folder's own primitives (relative to its descriptor, and the listing's own
#: entry type): their callers handle each error, and they are the drain's one way to touch a
#: pinned folder.
PRIMITIVE_CLASSES = {"_Folder"}

EXISTENCE_CALLS = {"exists", "is_dir", "is_file", "is_symlink", "lexists", "isdir", "isfile"}
STAT_CALLS = {"stat", "lstat"}
OS_ERRORS = {"OSError", "IOError", "EnvironmentError"}


def _empty(node: ast.expr | None) -> bool:
    """An empty container literal, or a tuple of nothing but empty values and ``None``."""
    if isinstance(node, ast.Tuple) and node.elts:
        return all(
            _empty(e) or (isinstance(e, ast.Constant) and e.value is None) for e in node.elts
        )
    if isinstance(node, (ast.Dict, ast.List, ast.Set, ast.Tuple)):
        return not getattr(node, "elts", None) and not getattr(node, "keys", None)
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"set", "frozenset", "dict", "list", "tuple"}
        and not node.args
    )


def _catches_os_error(handler: ast.ExceptHandler) -> bool:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(k, ast.Name) and k.id in OS_ERRORS for k in kinds)


def _raw_reads(tree: ast.AST, *, owner: bool) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []

    def visit(node: ast.AST, primitive: bool) -> None:
        if isinstance(node, ast.ClassDef):
            primitive = primitive or node.name in PRIMITIVE_CLASSES
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and not primitive
            and not (isinstance(node.func.value, ast.Name) and node.func.value.id == "known_read")
        ):
            name = node.func.attr
            if name in EXISTENCE_CALLS:
                found.append((node.lineno, f"{name}() answers false for any error"))
            elif name in STAT_CALLS and not owner:
                found.append((node.lineno, f"{name}() outside known_read"))
        if (
            isinstance(node, ast.ExceptHandler)
            and node.type is not None
            and _catches_os_error(node)
        ):
            for stmt in (sub for top in node.body for sub in ast.walk(top)):
                if isinstance(stmt, ast.Return) and _empty(stmt.value):
                    found.append((stmt.lineno, "except OSError returns an empty value"))
                elif isinstance(stmt, (ast.Assign, ast.AnnAssign)) and _empty(stmt.value):
                    found.append((stmt.lineno, "except OSError sets an empty value"))
        for child in ast.iter_child_nodes(node):
            visit(child, primitive)

    visit(tree, False)
    return found


@pytest.mark.parametrize("module", MODULES)
def test_the_drain_reads_through_known_read(module):
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    assert _raw_reads(tree, owner=False) == []


def test_the_owner_has_no_raw_existence_check():
    tree = ast.parse((SRC / OWNER).read_text(encoding="utf-8"))
    assert _raw_reads(tree, owner=True) == []


@pytest.mark.parametrize(
    "source",
    [
        "p.exists()",
        "os.path.lexists(p)",
        "p.is_dir()",
        "os.lstat(p)",
        "p.stat()",
        "try:\n    x()\nexcept OSError:\n    return {}",
        "try:\n    x()\nexcept (ValueError, OSError):\n    return set()",
        "try:\n    x()\nexcept OSError:\n    return [], None",
        "try:\n    x()\nexcept OSError:\n    rows = []",
        "try:\n    x()\nexcept OSError:\n    if y:\n        return {}",
    ],
)
def test_the_check_catches_each_raw_read(source):
    body = "def f(p):\n" + "\n".join("    " + line for line in source.splitlines())
    assert _raw_reads(ast.parse(body), owner=False)


def test_the_check_lets_a_known_absent_and_a_primitive_pass():
    body = (
        "def f(p):\n    try:\n        x()\n    except FileNotFoundError:\n        return {}\n"
        "class _Folder:\n    def lstat(self, n):\n        return os.lstat(n)\n"
    )
    assert _raw_reads(ast.parse(body), owner=False) == []


@pytest.mark.parametrize(
    ("err", "answer"),
    [
        (errno.ENOENT, "gone"),
        (errno.ENOTDIR, "gone"),
        (errno.EACCES, "unknown"),
        (errno.EIO, "unknown"),
    ],
)
def test_a_failed_read_is_unknown_and_only_a_missing_name_is_gone(
    monkeypatch, tmp_path, err, answer
):
    from kiro_crew.metrics import known_read

    def fail(*_a, **_k):
        raise OSError(err, "probe")

    monkeypatch.setattr(known_read, "os", SimpleNamespace(lstat=fail, stat=fail))  # its own
    read = known_read.lexists(tmp_path / "x")
    assert (read is known_read.UNKNOWN) is (answer == "unknown")
    assert known_read.gone(tmp_path / "x") is (answer == "gone")
    with pytest.raises(TypeError):
        bool(known_read.UNKNOWN)


def test_a_followed_link_that_loops_is_unknown_unless_the_caller_says_otherwise(
    monkeypatch, tmp_path
):
    """A looping link, followed, may be one being replaced: an app folder there is not
    known absent (its inbox would read private) and a config file there is not absent (the
    epoch would stay trusted). An install record there still never reads: no record."""
    from kiro_crew.apps import store_origin
    from kiro_crew.metrics import known_read

    def loops(*_a, **_k):
        raise OSError(errno.ELOOP, "probe")

    monkeypatch.setattr(known_read, "os", SimpleNamespace(stat=loops, lstat=loops))  # its own
    assert known_read.stat(tmp_path / "x") is known_read.UNKNOWN
    assert store_origin._maybe_app_folder(tmp_path / "x") is True
    assert store_origin._record_there(tmp_path / "x") is False
