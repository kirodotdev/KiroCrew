"""The boot image serves the gateway's imports, and nothing a module holds changes.

:mod:`kiro_crew.boot_image` answers imports from one file. These tests hold it to the
rule of a cache: a module it serves is the module Python would have made, and anything
that changed since the image was built (a source, a folder, the Python, the file itself)
is loaded from its own file again.
"""

from __future__ import annotations

import dataclasses
import gc
import importlib
import importlib.util
import io
import json
import linecache
import marshal
import os
import py_compile
import queue
import re
import shutil
import stat
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from kiro_crew import (
    boot_image,
    boot_image_fill,
    boot_image_refresh,
    docstring_drop,
    embeddings_child,
    packed_modules,
)
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.skipif(sys.version_info[:2] != (3, 12), reason="CPython 3.12 only"),
    # The children of this module start on one worker, one after another (D8).
    pytest.mark.xdist_group(name="boot_image_children"),
]


class Tree:
    """An importable package ``pkg_img`` of its own, and the image of it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.image = root / "img"
        self.write("pkg_img/__init__.py", '"""Package text."""\nTOP = 1\n')
        self.write("pkg_img/plain.py", "import os\n\n\ndef where():\n    return __file__\n")
        self.write("pkg_img/sub/__init__.py", "")
        self.write("pkg_img/sub/leaf.py", "VALUE = 'first'\n")
        self.names = ["pkg_img", "pkg_img.plain", "pkg_img.sub", "pkg_img.sub.leaf"]

    def write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def path_of(self, name: str) -> tuple[str, bool]:
        base = self.root.joinpath(*name.split("."))
        package = base.is_dir()
        return str(base / "__init__.py" if package else base.with_suffix(".py")), package

    def request(self, **over) -> dict:
        request = {
            "python": boot_image.python_identity(),
            "package_parent": str(self.root),
            "modules": [(n, *self.path_of(n)) for n in self.names],
            "until_ready": list(self.names),
            "codegen": {},
            "keep_codegen": [],
            "previous": str(self.image),
        }
        return request | over

    def build(self, *, sealed: bool = False, **over) -> None:
        self.image.write_bytes(boot_image_fill.build(self.request(**over), sealed=sealed))

    def open(self) -> boot_image.BootImage | None:
        return boot_image.BootImage.open(str(self.image))


@pytest.fixture
def tree(tmp_path, monkeypatch) -> Tree:
    monkeypatch.setattr(boot_image, "_PACKAGE_PARENT", str(tmp_path))
    monkeypatch.syspath_prepend(str(tmp_path))
    made = Tree(tmp_path)
    yield made
    for name in [n for n in sys.modules if n.split(".")[0] == "pkg_img"]:
        del sys.modules[name]  # flake-ok: this fixture's own throwaway package


@pytest.fixture
def serve(tree, monkeypatch):
    """Put the tree's image in front of the import system; returns the open image."""
    opened: list[boot_image.BootImage] = []

    def _serve() -> boot_image.BootImage:
        image = tree.open()
        assert image is not None
        opened.append(image)
        finder = boot_image._Finder(image)
        monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])
        importlib.invalidate_caches()
        return image

    yield _serve
    for image in opened:
        image.close()


def test_a_served_module_is_the_module_its_file_makes(tree, serve) -> None:
    tree.build()
    image = serve()
    leaf = importlib.import_module("pkg_img.sub.leaf")
    plain = importlib.import_module("pkg_img.plain")
    package = sys.modules["pkg_img"]
    assert image.served == {"pkg_img", "pkg_img.sub", "pkg_img.sub.leaf", "pkg_img.plain"}
    assert leaf.VALUE == "first" and plain.where() == tree.path_of("pkg_img.plain")[0]
    assert package.__path__ == [str(tree.root / "pkg_img")]
    assert leaf.__package__ == "pkg_img.sub" and package.__package__ == "pkg_img"
    assert plain.__cached__ == importlib.util.cache_from_source(plain.__file__)
    assert plain.__spec__.loader.get_source("pkg_img.plain").startswith("import os")
    # Only this package's docstrings are dropped.
    assert package.__doc__ == "Package text."


def test_an_edited_module_is_loaded_from_its_file(tree, serve) -> None:
    tree.build()
    tree.write("pkg_img/sub/leaf.py", "VALUE = 'second!'\n")
    image = serve()
    assert importlib.import_module("pkg_img.sub.leaf").VALUE == "second!"
    assert "pkg_img.sub.leaf" not in image.served and "pkg_img.sub" in image.served


def test_an_edit_that_keeps_the_size_is_seen_by_its_time(tree, serve) -> None:
    path = tree.root / "pkg_img/sub/leaf.py"
    tree.build()
    tree.write("pkg_img/sub/leaf.py", "VALUE = 'other'\n")
    stamp = path.stat().st_mtime_ns + 2_000_000_000
    os.utime(path, ns=(stamp, stamp))
    serve()
    assert importlib.import_module("pkg_img.sub.leaf").VALUE == "other"


def test_a_module_that_became_a_package_resolves_to_the_package(tree, serve) -> None:
    """A folder that changed is looked up again: a package wins over a module file."""
    folder = tree.root / "pkg_img/sub"
    # Both stamps are set here, two seconds apart: the least a volume that stores
    # two-second stamps keeps apart.
    before = 1_700_000_000 * 10**9
    os.utime(folder, ns=(before, before))
    tree.build()
    tree.write("pkg_img/sub/leaf/__init__.py", "VALUE = 'package'\n")
    os.utime(folder, ns=(before + 2 * 10**9, before + 2 * 10**9))
    serve()
    assert importlib.import_module("pkg_img.sub.leaf").VALUE == "package"


def test_a_name_that_changed_before_the_build_is_left_to_python(tree, serve) -> None:
    """The build records a folder's time as proof that its names still mean the files it
    stored. A package that now shadows a stored file must not be covered by that proof,
    whether this start named the module or an earlier image did."""
    tree.build()
    old_file = [("pkg_img.sub.leaf", str(tree.root / "pkg_img/sub/leaf.py"), False)]
    tree.write("pkg_img/sub/leaf/__init__.py", "VALUE = 'package'\n")
    package = [("pkg_img", *tree.path_of("pkg_img"))]
    for modules in (package + old_file, package):
        tree.build(modules=modules)
        image = tree.open()
        assert "pkg_img" in image._rows and "pkg_img.sub.leaf" not in image._rows
        image.close()
    serve()
    assert importlib.import_module("pkg_img.sub.leaf").VALUE == "package"


def test_a_module_beside_a_folder_of_its_name_is_not_stored(tree) -> None:
    """The folder becomes the package when it gets an ``__init__.py``, and the parent
    folder's time does not move then."""
    tree.write("pkg_img/sub/leaf/data.json", "{}")
    tree.build()
    image = tree.open()
    assert "pkg_img.sub.leaf" not in image._rows and image.left_out == {"pkg_img.sub.leaf"}
    image.close()


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="needs no-follow opens")
def test_a_source_behind_a_link_is_not_read(tree, tmp_path) -> None:
    """The build runs outside the sandbox over folders a sandboxed agent may write."""
    secret = tmp_path / "secret.json"
    secret.write_text('{"token": "not-for-the-image"}', encoding="utf-8")
    leaf = tree.root / "pkg_img/sub/leaf.py"
    leaf.unlink()
    leaf.symlink_to(secret)
    tree.build()
    assert b"not-for-the-image" not in tree.image.read_bytes()
    image = tree.open()
    assert image.left_out == {"pkg_img.sub.leaf"}
    image.close()


def test_a_stale_pyc_never_reaches_the_image(tree, serve) -> None:
    """A ``.pyc`` is checked by whole seconds: an edit of the same size in the same second
    leaves it stale, and the image must hold the source's own code."""
    leaf = tree.root / "pkg_img/sub/leaf.py"
    os.utime(leaf, ns=(1_700_000_000_100_000_000, 1_700_000_000_100_000_000))
    py_compile.compile(str(leaf), doraise=True)
    leaf.write_text("VALUE = 'fresh'\n", encoding="utf-8")
    os.utime(leaf, ns=(1_700_000_000_800_000_000, 1_700_000_000_800_000_000))
    tree.build()
    serve()
    assert importlib.import_module("pkg_img.sub.leaf").VALUE == "fresh"


def test_a_finalizer_that_imports_during_a_read_does_not_hang(tree, serve) -> None:
    """Cyclic GC can run a finalizer in the middle of a load, and that finalizer may
    import: nothing may wait for a lock this thread holds."""
    tree.build()
    image = serve()

    class Imports:
        done = False

        def __init__(self) -> None:
            self.me = self

        def __del__(self) -> None:
            if not Imports.done:
                image.raw(0, 1)
                Imports.done = True

    raw = image.raw

    def collecting(*at):
        Imports()
        gc.collect()
        return raw(*at)

    image.raw = collecting
    try:
        assert importlib.import_module("pkg_img.sub.leaf").VALUE == "first"
    finally:
        del image.raw
    assert Imports.done and not any(type(v).__module__ == "_thread" for v in vars(image).values())


def test_another_tools_import_hook_still_sees_what_the_image_serves(tree, monkeypatch) -> None:
    tree.build()
    seen: list[str] = []

    class Hook:
        @staticmethod
        def find_spec(name, path=None, target=None):
            seen.append(name)

    monkeypatch.setattr(sys, "meta_path", [Hook, *sys.meta_path])
    image = tree.open()
    docstring_drop.install()
    docstring_drop.insert_finder(boot_image._Finder(image), before=docstring_drop._Finder)
    importlib.import_module("pkg_img.sub.leaf")
    assert "pkg_img.sub.leaf" in image.served
    assert {"pkg_img", "pkg_img.sub", "pkg_img.sub.leaf"} <= set(seen)
    image.close()


def test_a_windows_listing_is_not_trusted_past_the_start(tree, serve) -> None:
    """On Windows one folder listing answers for its files while the start imports. Once
    the gateway serves, a file edited since is seen again."""
    tree.build()
    image = serve()
    image._listings = {}  # the Windows arm, on any host
    importlib.import_module("pkg_img.sub")
    importlib.import_module("pkg_img.plain")
    assert image._listings
    tree.write("pkg_img/sub/leaf.py", "VALUE = 'edited later'\n")
    image.forget_folders()
    assert importlib.import_module("pkg_img.sub.leaf").VALUE == "edited later"


def test_a_changed_folder_still_serves_the_files_that_did_not_change(tree, serve) -> None:
    tree.build()
    folder = tree.root / "pkg_img"
    before = folder.stat().st_mtime_ns
    tree.write("pkg_img/added.py", "NEW = 1\n")
    os.utime(folder, ns=(before + 10**9, before + 10**9))
    image = serve()
    importlib.import_module("pkg_img.plain")
    assert "pkg_img.plain" in image.served
    assert importlib.import_module("pkg_img.added").NEW == 1


def test_a_top_level_name_earlier_on_the_path_wins(tree, serve, tmp_path, monkeypatch) -> None:
    tree.build()
    other = tmp_path / "earlier"
    (other / "pkg_img").mkdir(parents=True)
    (other / "pkg_img/__init__.py").write_text("TOP = 'other'\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(other))
    serve()
    assert importlib.import_module("pkg_img").TOP == "other"


def test_a_sealed_image_counts_only_in_the_desktop_app(tree, monkeypatch) -> None:
    """In a checkout or a venv it would hide every later edit and pull."""
    tree.build(sealed=True)
    assert tree.open() is None
    monkeypatch.setattr("kiro_crew.platform_compat.is_bundled_interpreter", lambda: True)
    image = tree.open()
    assert image is not None and image.sealed
    image.close()


def test_a_sealed_tree_works_where_it_was_moved(tree, serve, tmp_path, monkeypatch) -> None:
    """A build makes the image under one path and the app runs from another, with other
    file times. The code names the file it is in: the facades compare the two."""
    monkeypatch.setattr("kiro_crew.platform_compat.is_bundled_interpreter", lambda: True)
    tree.build(sealed=True)
    moved = tmp_path / "moved"
    moved.mkdir()
    shutil.move(tree.root / "pkg_img", moved / "pkg_img")
    for path in (moved / "pkg_img").rglob("*.py"):
        os.utime(path, ns=(10**18, 10**18))
    tree.root = moved
    monkeypatch.setattr(boot_image, "_PACKAGE_PARENT", str(moved))
    monkeypatch.syspath_prepend(str(moved))
    image = serve()
    plain = importlib.import_module("pkg_img.plain")
    assert "pkg_img.plain" in image.served
    assert plain.where.__code__.co_filename == plain.__file__ == str(moved / "pkg_img/plain.py")


#: Opens the sealed image at argv[1] as the first thing the package does.
_OPEN_FIRST = """\
import sys, types
package = types.ModuleType("kiro_crew")
package.__path__ = [sys.argv[2]]
sys.modules["kiro_crew"] = package
from kiro_crew import boot_image
assert boot_image.BootImage.open(sys.argv[1]) is None  # sealed, and no desktop app
print(*sys.modules)
"""


def test_an_open_loads_nothing_the_image_could_have_served(tree) -> None:
    """What loads before the image is open comes from its own files. The platform layer is
    a hundred modules, and hashlib brings OpenSSL's libraries."""
    tree.build(sealed=True)
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", _OPEN_FIRST, str(tree.image), boot_image._PACKAGE_DIR],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tree.root,
        timeout=default_timeout(),
    )
    assert result.returncode == 0, result.stderr
    loaded = result.stdout.split()
    assert {n for n in loaded if n.startswith("kiro_crew.")} == {
        "kiro_crew.boot_image",
        "kiro_crew.boot_prefetch",
        "kiro_crew.docstring_drop",
        "kiro_crew.helper_codegen",  # the codegen key and pattern hook, stdlib only
        "kiro_crew.packed_modules",
        "kiro_crew.platform_compat_bundle",
    }
    assert not {"asyncio", "hashlib", "logging", "ssl"} & set(loaded)


@pytest.fixture
def check_tree(tree, monkeypatch, capsys):
    """``packaging/build_boot_image.py --check`` on the tree; what it said."""
    path = Path(__file__).resolve().parents[1] / "packaging" / "build_boot_image.py"
    spec = importlib.util.spec_from_file_location("build_boot_image_check", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr("kiro_crew.platform_compat.is_bundled_interpreter", lambda: True)
    monkeypatch.setattr(boot_image, "image_path", lambda: str(tree.image))

    def check() -> str:
        assert script.main(["--check"]) == 0
        return capsys.readouterr().out

    return check


def test_a_packager_learns_that_a_sealed_image_is_out_of_date(tree, check_tree) -> None:
    """The app would run the old code of a file changed after the build, and say nothing."""
    tree.build(sealed=True)
    assert "the files of its 4 modules are unchanged" in check_tree()

    # The same size and the same time: only the text tells.
    leaf = tree.root / "pkg_img/sub/leaf.py"
    before = leaf.stat()
    tree.write("pkg_img/sub/leaf.py", "VALUE = 'other'\n")
    os.utime(leaf, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert leaf.stat().st_size == before.st_size
    (tree.root / "pkg_img/plain.py").unlink()
    with pytest.raises(
        SystemExit, match=r"2 module\(s\) changed .*: pkg_img\.plain, pkg_img\.sub\.leaf"
    ):
        check_tree()

    tree.names.remove("pkg_img.plain")
    tree.build(sealed=True)
    assert "its 3 modules" in check_tree()


@pytest.fixture
def packed(tree, monkeypatch) -> dict:
    """The tree as the Windows desktop build has it, its modules in an archive. Returns what
    a request for its image names."""
    script = Path(__file__).resolve().parents[1] / "packaging" / "pack_python_modules.py"
    spec = importlib.util.spec_from_file_location("pack_python_modules", script)
    packer = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, packer)  # dataclasses looks it up
    spec.loader.exec_module(packer)
    for name in ("path_hooks", "path_importer_cache", "excepthook"):
        value = getattr(sys, name)
        monkeypatch.setattr(sys, name, value if callable(value) else value.copy())
    monkeypatch.setattr(packed_modules, "_roots", {})
    monkeypatch.setattr(packed_modules, "_taught", False)
    monkeypatch.setattr(linecache, "updatecache", linecache.updatecache)
    named = {"modules": [(name, *tree.path_of(name)) for name in tree.names]}
    modules = packer.survey(tree.root)
    packer.write_archive(tree.root / packed_modules.ARCHIVES[""], tree.root, modules)
    shutil.rmtree(tree.root / "pkg_img")
    packed_modules.install(str(tree.root))
    return named


def test_a_packed_tree_has_an_image_of_its_modules(
    tree, serve, packed, check_tree, monkeypatch
) -> None:
    tree.build(sealed=True, **packed)
    assert "the files of its 4 modules are unchanged" in check_tree()
    image = serve()
    leaf = importlib.import_module("pkg_img.sub.leaf")
    plain = importlib.import_module("pkg_img.plain")
    assert image.served == set(tree.names) and leaf.VALUE == "first"
    # What a traceback reads, and a start whose image is damaged.
    assert plain.__spec__.loader.get_source("pkg_img.plain").startswith("import os")
    monkeypatch.setattr(image, "raw", lambda *_at: b"")
    assert _reload("pkg_img.sub.leaf").VALUE == "first"


def test_a_file_that_cannot_be_read_does_not_pass_for_its_packed_module(
    tree, packed, check_tree
) -> None:
    """A real file wins over the archive, so what the archive holds says nothing of it."""
    tree.build(sealed=True, **packed)
    (tree.root / "pkg_img/plain.py").mkdir(parents=True)  # there, and no text to read
    with pytest.raises(SystemExit, match=r"1 module\(s\) changed .*: pkg_img\.plain\n"):
        check_tree()


def test_a_tree_without_a_sealed_image_does_not_pass_the_check(tree, check_tree) -> None:
    for make in (lambda: None, tree.build):
        make()
        with pytest.raises(SystemExit, match="no boot image that its Python can use"):
            check_tree()


def _damage_version(data: bytes) -> bytes:
    return data.replace(boot_image.MAGIC, b"X" * len(boot_image.MAGIC), 1)


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda data: data[: len(data) // 2], id="truncated"),
        pytest.param(lambda data: b"", id="empty"),
        pytest.param(lambda data: data + b"x", id="longer"),
        pytest.param(_damage_version, id="another-format"),
    ],
)
def test_a_damaged_file_is_no_image(tree, damage) -> None:
    tree.build()
    tree.image.write_bytes(damage(tree.image.read_bytes()))
    assert tree.open() is None


def test_an_image_of_another_python_is_not_used(tree, monkeypatch) -> None:
    tree.build()
    assert tree.open() is not None
    monkeypatch.setattr(boot_image, "python_identity", lambda: ("cpython-399",))
    assert tree.open() is None


def test_an_image_made_by_other_code_is_not_used(tree, monkeypatch) -> None:
    """A fix to what makes the entries must reach the entries an older build made."""
    tree.build()
    assert [leaf for leaf, *_ in boot_image.maker_stamps()] == [
        "boot_image.py",
        "boot_image_fill.py",
        "docstring_drop.py",
    ]
    monkeypatch.setattr(boot_image, "maker_stamps", lambda: [("boot_image.py", 1, 1)])
    assert tree.open() is None


def test_a_damaged_entry_falls_back_to_the_file(tree, serve, monkeypatch) -> None:
    tree.build()
    image = serve()
    monkeypatch.setattr(image, "raw", lambda *_at: (_ for _ in ()).throw(EOFError()))
    assert importlib.import_module("pkg_img.sub.leaf").VALUE == "first"
    assert image.served == set()
    # Only this package may lose its docstrings, on this path too.
    assert sys.modules["pkg_img"].__doc__ == "Package text."


#: A gateway that holds an image open while another machine that shares its folder cuts the
#: file short. A page of a mapped file that is gone ends the process with SIGBUS.
_CUT_SHORT = """\
import os, sys
root, image_path = sys.argv[1:]
from kiro_crew import boot_image
boot_image._PACKAGE_PARENT = root
image = boot_image.BootImage.open(image_path)
sys.path.insert(0, root)
sys.meta_path.insert(0, boot_image._Finder(image))
os.truncate(image_path, 0)
import pkg_img.sub.leaf
print(pkg_img.sub.leaf.VALUE, len(image.served))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="a mapped file cannot be cut short there")
def test_a_file_that_goes_away_during_the_start_ends_nothing(tree) -> None:
    tree.build()
    result = subprocess.run(
        [sys.executable, "-c", _CUT_SHORT, str(tree.root), str(tree.image)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=tree.root,
        timeout=default_timeout(),
    )
    assert (result.returncode, result.stdout.split()) == (0, ["first", "0"]), result.stderr[-2000:]


def test_a_read_that_outlives_the_close_still_reads_this_file(tree) -> None:
    """The start ends on one thread while another still imports: a number closed under that
    read could already name another file."""
    tree.build()
    image = tree.open()
    file = image._file
    whole = file.read(0, file.size)
    image.close()
    with pytest.raises(OSError):
        image.raw(0, 1)
    if sys.platform != "win32":
        assert file.read(0, file.size) == whole == tree.image.read_bytes()


# --- dataclasses and re ---------------------------------------------------------------


@pytest.fixture
def codegen(tree, monkeypatch):
    """Two starts: the first records, the second answers from the image it made."""
    monkeypatch.setattr(boot_image, "_root_prefixes", lambda: (str(tree.root) + os.sep,))
    made: list[boot_image._Codegen] = []

    def start(image: boot_image.BootImage | None) -> boot_image._Codegen:
        hooks = boot_image._Codegen(image)
        hooks.install()
        made.append(hooks)
        return hooks

    yield start
    for hooks in made:
        hooks.uninstall()
        if hooks.image is not None:
            hooks.image.close()
    assert "exec" not in vars(dataclasses)


_PATTERNS = """\
import dataclasses, re
A = re.compile(r"(?P<year>\\d{4})-(?P<month>\\d\\d)", re.I | re.X)
B = re.compile(rb"[a-f]+(x)?")
C = re.compile("(?i:h)ello|[^\\\\W\\\\d_]")

@dataclasses.dataclass(frozen=True, order=True)
class Point:
    x: int
    y: int = 2
    tags: list = dataclasses.field(default_factory=list, compare=False)
"""


def _facts(module: types.ModuleType) -> dict:
    a, b, c, point = module.A, module.B, module.C, module.Point
    match = a.match("2026-12")
    return {
        "a": (a.pattern, a.flags, a.groups, dict(a.groupindex), match and match.groupdict()),
        "b": (b.pattern, b.flags, b.groups, b.fullmatch(b"abcx").groups()),
        "c": [c.match(t) is not None for t in ("Hello", "é", "5", "_")],
        "point": (repr(point(1)), point(1) < point(1, 3), hash(point(1)) == hash(point(1))),
    }


def _reload(name: str) -> types.ModuleType:
    re.purge()
    sys.modules.pop(name, None)  # flake-ok: a module of this test's own package
    return importlib.import_module(name)


def test_stored_patterns_and_dataclasses_behave_as_fresh_ones(tree, codegen) -> None:
    tree.write("pkg_img/made.py", _PATTERNS)
    plain = _facts(_reload("pkg_img.made"))
    first = codegen(None)
    recorded = _facts(_reload("pkg_img.made"))
    first.uninstall()
    kinds = [kind for kind, _text, _flags in first.missing.values()]
    assert kinds.count("re") == 3 and kinds.count("dataclass") >= 6
    tree.build(codegen=first.missing)
    second = codegen(tree.open())
    served = _facts(_reload("pkg_img.made"))
    assert plain == recorded == served
    assert second.missing == {} and second.image.used_codegen == set(first.missing)


def test_only_what_a_module_body_makes_is_recorded(tree, codegen) -> None:
    """A pattern compiled later can hold a secret or what a person typed, and an app's
    module is not the install's code: neither may reach the file."""
    tree.write("pkg_img/lazy.py", "import re\n\n\ndef find(text):\n    return re.compile(text)\n")
    hooks = codegen(None)
    module = _reload("pkg_img.lazy")
    module.find("sk-secret-value")
    outside = tree.root.parent / f"{tree.root.name}-app.py"
    outside.write_text("import re\nX = re.compile('from-an-app')\n", encoding="utf-8")
    spec = importlib.util.spec_from_file_location("an_app", outside)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))
    assert hooks.missing == {}


def test_a_pattern_that_warns_keeps_warning(tree, codegen) -> None:
    tree.write("pkg_img/warns.py", "import re\nX = re.compile('[[a]')\n")
    hooks = codegen(None)
    source = tree.path_of("pkg_img.warns")[0]
    with pytest.warns(FutureWarning) as first:
        _reload("pkg_img.warns")
    assert len(hooks.missing) == 1
    hooks.uninstall()
    tree.build(codegen=hooks.missing)
    codegen(tree.open())
    with pytest.warns(FutureWarning) as second:
        _reload("pkg_img.warns")
    # The warning names the module that holds the pattern, so a filter still finds it.
    assert [w.filename for w in (*first, *second)] == [source, source]


# --- the order of a start -------------------------------------------------------------


@pytest.fixture
def started(tree, monkeypatch):
    """This process as a gateway start whose imports the image records or serves."""
    monkeypatch.setattr(boot_image._State, "at_ready", ())
    monkeypatch.setattr(boot_image._State, "finder", None)
    monkeypatch.setattr(boot_image._State, "codegen", boot_image._Codegen(None))
    monkeypatch.setattr(boot_image, "_REFRESH_MODULES", 1)


def test_a_start_records_in_which_order_its_modules_finished(tree, started) -> None:
    """A module that imports another one ends after it. What loads once the start is ready
    is in the image, not in the order."""
    tree.write("pkg_img/outer.py", "from pkg_img.sub import leaf\nfrom pkg_img import plain\n")
    tree.write("pkg_img/later.py", "")
    importlib.import_module("pkg_img.outer")
    boot_image.start_is_ready()
    importlib.import_module("pkg_img.later")
    request = boot_image.refresh_request()
    order = [name for name in request["until_ready"] if name.startswith("pkg_img")]
    assert order == ["pkg_img", "pkg_img.sub", "pkg_img.sub.leaf", "pkg_img.plain", "pkg_img.outer"]
    assert "pkg_img.later" in {name for name, *_ in request["modules"]}
    # No C module and no name without a source: only what the image can vouch for.
    assert set(request["until_ready"]) <= {name for name, *_ in request["modules"]}


def test_the_order_leaves_out_what_is_loaded_and_what_changed(
    tree, serve, started, monkeypatch
) -> None:
    """It says what to import early and nothing else: a module it cannot vouch for loads
    when an import statement asks for it, or fails there."""
    assert list(boot_image.modules_until_ready()) == []  # no image
    tree.write("pkg_img/gone.py", "")
    tree.names.append("pkg_img.gone")
    tree.build()
    image = serve()
    monkeypatch.setattr(boot_image._State, "finder", boot_image._Finder(image))
    (tree.root / "pkg_img/gone.py").unlink()
    tree.write("pkg_img/plain.py", "CHANGED = True\n")
    steps = boot_image.modules_until_ready()
    assert next(steps) == "pkg_img"
    importlib.import_module("pkg_img.sub")  # by another import statement, meanwhile
    assert list(steps) == ["pkg_img.sub.leaf"]


def test_a_package_comes_after_what_it_needs_from_elsewhere(
    tree, serve, started, monkeypatch
) -> None:
    """A submodule that its package imports ends before the package, and its name alone
    would run the whole package in one step."""
    tree.write(
        "pkg_img/eager/__init__.py", "from pkg_img.eager import part\nimport pkg_img.plain\n"
    )
    tree.write("pkg_img/eager/part.py", "")
    importlib.import_module("pkg_img.eager")
    boot_image.start_is_ready()
    order = [n for n in boot_image.refresh_request()["until_ready"] if n.startswith("pkg_img.")]
    assert order == ["pkg_img.eager.part", "pkg_img.plain", "pkg_img.eager"]
    tree.names = ["pkg_img", *order]
    tree.build()
    for name in order:
        del sys.modules[name]  # flake-ok: this test's own throwaway package
    monkeypatch.setattr(boot_image._State, "finder", boot_image._Finder(serve()))
    steps = []
    for name in boot_image.modules_until_ready():
        importlib.import_module(name)
        steps.append(name)
    assert steps == ["pkg_img.plain", "pkg_img.eager"] and "pkg_img.eager.part" in sys.modules


def test_the_order_of_a_sealed_tree_names_what_it_holds_no_code_of(tree, monkeypatch) -> None:
    """Its tree still has that module (``_build_info``, which packaging rewrites last), so it
    is imported in its turn too. Any other image names only what it can check."""
    order = ["pkg_img", "dependency", "pkg_img.plain"]
    monkeypatch.setattr("kiro_crew.platform_compat.is_bundled_interpreter", lambda: True)
    for sealed in (True, False):
        tree.build(sealed=sealed, until_ready=order)
        image = tree.open()
        assert image.until_ready == (order if sealed else ["pkg_img", "pkg_img.plain"])
        assert [n for n in order if image.may_import_early(n)] == image.until_ready
        image.close()


# --- when a new image is made ---------------------------------------------------------


def test_a_new_image_keeps_what_only_an_earlier_start_loaded(tree) -> None:
    """Two homes of one install load different channels and apps: neither start's image
    may drop the other's modules, or each start would build again."""
    key = boot_image._codegen_key(b"re", "abc", 0)
    tree.build(codegen={key: ("re", "abc", 0)})
    tree.names = ["pkg_img", "pkg_img.plain"]
    tree.write("pkg_img/plain.py", "CHANGED = True\n")
    tree.build()
    image = tree.open()
    assert set(image._rows) >= {"pkg_img", "pkg_img.plain", "pkg_img.sub.leaf"}
    assert image.is_fresh(image.entry("pkg_img.plain")) and image.codegen_value(key) is not None
    image.close()


def test_an_older_entry_whose_file_is_gone_is_dropped(tree) -> None:
    tree.build()
    (tree.root / "pkg_img/sub/leaf.py").unlink()
    tree.names.remove("pkg_img.sub.leaf")
    tree.build()
    image = tree.open()
    assert "pkg_img.sub.leaf" not in image._rows
    image.close()


@pytest.mark.parametrize(
    "setting",
    [("dont_write_bytecode", True), ("pycache_prefix", "/elsewhere")],
    ids=["no-bytecode", "redirected"],
)
def test_no_image_is_written_where_python_writes_no_bytecode(monkeypatch, setting) -> None:
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(sys, "pycache_prefix", None)
    assert boot_image.writable_path() == boot_image.image_path()
    monkeypatch.setattr(sys, *setting)
    assert boot_image.writable_path() is None


def test_no_image_is_written_into_a_bundled_app(monkeypatch) -> None:
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(sys, "pycache_prefix", None)
    monkeypatch.setattr("kiro_crew.platform_compat.is_bundled_interpreter", lambda: True)
    assert boot_image.writable_path() is None


def test_a_build_that_fails_leaves_the_image_that_was_there(tree, monkeypatch) -> None:
    tree.build()
    before = tree.image.read_bytes()
    monkeypatch.setattr(boot_image, "refresh_request", lambda: tree.request(python=("other",)))
    monkeypatch.setattr(boot_image, "writable_path", lambda: str(tree.image))
    boot_image_refresh.refresh()
    assert tree.image.read_bytes() == before
    assert sorted(p.name for p in tree.root.glob("img*")) == ["img"]


@pytest.mark.parametrize("stopping", [True, False])
def test_only_a_build_that_fails_by_itself_is_news(tree, monkeypatch, caplog, stopping) -> None:
    """A stop or a restart in the build's half minute ends it on purpose."""

    def ended(*_args, **_kwargs) -> int:
        boot_image_refresh._compile.stopping = stopping
        return -9

    monkeypatch.setattr(boot_image_refresh._compile, "run", ended)
    boot_image_refresh._build(tree.request(), tree.root / "out.image")
    assert ("the build ended with exit -9" in caplog.text) is not stopping


def test_the_image_is_no_easier_to_write_than_a_pyc(tree, monkeypatch) -> None:
    """The build must not hand another account the gateway's code through a loose umask,
    nor write through a link planted at its temporary name."""
    victim = tree.root / "victim"
    victim.write_text("keep", encoding="utf-8")
    target = tree.root / "out.image"
    monkeypatch.setattr(boot_image, "_PACKAGE_PARENT", str(Path(boot_image.__file__).parents[1]))
    request = tree.request(package_parent=boot_image._PACKAGE_PARENT, modules=[], until_ready=[])
    if hasattr(os, "O_NOFOLLOW"):
        for suffix in ("tmp", "log"):
            (tree.root / f"{target.name}.{os.getpid()}.{suffix}").symlink_to(victim)
    before = os.umask(0)
    try:
        boot_image_refresh._build(request, target)
    finally:
        os.umask(before)
    assert target.is_file() and not target.is_symlink()
    assert victim.read_text(encoding="utf-8") == "keep"
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_the_build_runs_this_very_package(tree, monkeypatch, tmp_path) -> None:
    """The child starts in another folder, where a relative ``PYTHONPATH`` is another
    checkout or nothing: its first path entry is this package's own parent."""
    monkeypatch.setenv("PYTHONPATH", "src")
    first, second = boot_image_refresh._child_environment()["PYTHONPATH"].split(os.pathsep)
    assert (first, second) == (boot_image._PACKAGE_PARENT, "src")
    target = tmp_path / "other.image"
    boot_image_refresh._build(tree.request(package_parent="/another/checkout"), target)
    assert not target.exists()


#: The build's child, which says when it asks for its request.
_BUILD = """\
import sys
from kiro_crew import boot_image_fill
class Stdin:
    class buffer:
        @staticmethod
        def read():
            print("asks", flush=True)
            return sys.__stdin__.buffer.read()
sys.stdin = Stdin
boot_image_fill.main([sys.argv[1]])
"""
#: A gateway that is killed while its build runs.
_KILLED_GATEWAY = """\
import signal, subprocess, sys
child = subprocess.Popen([sys.executable, *sys.argv[1:]], stdout=subprocess.PIPE)
child.stdout.readline()
signal.raise_signal(signal.SIGKILL)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="there the child asks for its parent's pid")
def test_a_build_ends_with_a_gateway_that_was_killed(tmp_path) -> None:
    """Its Python runs from the gateway's folder, which an update wants to remove."""
    read, write = os.pipe()  # held open here: the build never gets an end of its request
    try:
        # Returns once nothing holds the output any more, the build included.
        result = subprocess.run(
            [sys.executable, "-c", _KILLED_GATEWAY, "-c", _BUILD, str(tmp_path / "out")],
            stdin=read,
            stderr=subprocess.PIPE,
            cwd=tmp_path,
            timeout=default_timeout(),
        )
    finally:
        os.close(read)
        os.close(write)
    assert result.returncode == -9 and not list(tmp_path.iterdir())


def test_a_build_watches_the_gateway_and_not_its_own_parent(tree, monkeypatch) -> None:
    """On Windows its parent can be a launcher, which outlives the gateway."""
    told: list[list[str]] = []
    monkeypatch.setattr(embeddings_child, "parent_identity_argv", lambda: ["4711", "born"])
    monkeypatch.setattr(boot_image_refresh._compile, "run", lambda argv, **_: told.append(argv))
    boot_image_refresh._build(tree.request(), tree.root / "out.image")
    ours = told[0][told[0].index("kiro_crew.boot_image_fill") + 1 :]

    watched: queue.Queue[tuple[int, str | None]] = queue.Queue()
    monkeypatch.setattr(embeddings_child, "_watch_parent", lambda *who: watched.put(who))
    of_another_python = types.SimpleNamespace(loads=lambda _request: {"python": ("other",)})
    monkeypatch.setattr(boot_image_fill, "marshal", of_another_python)
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO()))
    assert boot_image_fill.main(ours) == 2
    assert watched.get(timeout=default_timeout()) == (4711, "born")


def test_what_a_killed_gateway_left_is_removed_later(tree, tmp_path) -> None:
    target = tmp_path / "x.image"
    old, running = tmp_path / "x.image.11.tmp", tmp_path / "x.image.12.tmp"
    for path in (target, old, running):
        path.write_bytes(b"x")
    os.utime(old, (1_000_000_000, 1_000_000_000))
    boot_image_refresh._drop_leftovers(target)
    assert sorted(p.name for p in tmp_path.glob("x.image*")) == ["x.image", "x.image.12.tmp"]


# --- the whole gateway import, in children --------------------------------------------

#: Imports the gateway's modules as ``kirocrew gateway`` does, with the image at argv[1],
#: one at a time in the image's order for ``steps``. Writes a new image for ``build``, and
#: prints what the process holds.
_CHILD = """\
import json, sys
path, mode = sys.argv[1:3]
sys.argv = ["kirocrew", "gateway"]
from kiro_crew import boot_image, boot_image_refresh
boot_image.image_path = boot_image.writable_path = lambda: path
from kiro_crew._bootstrap import prepare_gateway_imports
if mode == "prepare":
    from kiro_crew import first_start_prep
    sys.exit(first_start_prep.main())
prepare_gateway_imports()
if mode == "first":
    from kiro_crew import staged_start
    from kiro_crew.cli_gateway_arguments import gateway_parser
    staged = staged_start.wanted(gateway_parser().parse_args([]), live_target=False)
    import kiro_crew.dashboard.first_stage
    served = boot_image._State.finder.image.served
    print(json.dumps({"staged": staged, "stage": "kiro_crew.dashboard.first_stage" in served,
                      "order": list(boot_image.modules_until_ready())}))
    sys.exit()
steps = 0
if mode == "steps":
    import importlib
    for name in boot_image.modules_until_ready():
        importlib.import_module(name)
        steps += 1
import kiro_crew.cli, kiro_crew.cli_server, kiro_crew.dashboard.server, kiro_crew.slack.gateway
finder = boot_image._State.finder
served = len(finder.image.served) if finder else 0
if mode == "build":
    boot_image.start_is_ready()
    boot_image_refresh.refresh()
def shape(module):
    spec = module.__spec__
    return [module.__file__, module.__package__, module.__cached__, bool(module.__doc__),
            sorted(k for k in vars(module) if k != "__builtins__"), spec.origin,
            list(spec.submodule_search_locations or [])]
print(json.dumps({
    "served": served,
    "steps": steps,
    "modules": {n: shape(m) for n, m in sorted(sys.modules.items())
                if n.startswith("kiro_crew.") and getattr(m, "__file__", None)
                and not n.startswith("kiro_crew.boot_image")},
}))
"""


#: For the tests whose children import the whole gateway one after another: up to 55 s on a
#: Windows runner. Their one deadline is half of this, about ten times that.
whole_gateway = pytest.mark.timeout(1200)


def _child(image: Path, mode: str, home: Path, deadline: float) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KIROCREW_BOOT")}
    env |= {"KIROCREW_HOME": str(home / "crew"), "KIRO_HOME": str(home / "kiro")}
    env.pop("PYTHONPYCACHEPREFIX", None)
    result = subprocess.run(
        [sys.executable, "-c", _CHILD, str(image), mode],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=home,
        timeout=deadline - time.monotonic(),  # flake-ok: one deadline for every child
    )
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout.splitlines()[-1]) if result.stdout else {}


@whole_gateway
def test_the_first_start_after_an_update_is_a_staged_one(tmp_path) -> None:
    """An update writes the new version's image before the switch. With no order in it, the
    start would load everything before it answers."""
    deadline = time.monotonic() + default_timeout()
    image = tmp_path / "gateway.image"
    _child(image, "prepare", tmp_path, deadline)
    first = _child(image, "first", tmp_path, deadline)
    assert (first["staged"], first["stage"]) == (True, True)
    # What a saved chat needs before the rest, and no command line.
    order = first["order"]
    chats, rest = "kiro_crew.dashboard.first_stage_chat", "kiro_crew.dashboard.server"
    assert order.index(chats) < order.index(rest)
    assert "kiro_crew.cli" not in order


#: What a gateway start imports first, on a Python with no blake2 of its own: one built
#: without it, or a distribution's on a host in FIPS mode.
_NO_BLAKE2 = """\
import sys
sys.modules["_blake2"] = None
sys.argv = ["kirocrew", "gateway"]
from kiro_crew._bootstrap import prepare_gateway_imports
prepare_gateway_imports()
from kiro_crew import boot_image, docstring_drop, gateway_entry, staged_start
from kiro_crew.cli_gateway_arguments import gateway_parser
print(docstring_drop._Finder in sys.meta_path,
      staged_start.wanted(gateway_parser().parse_args([]), live_target=False),
      boot_image.refresh_request())
"""


def test_a_python_without_blake2_starts_without_an_image(tmp_path) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _NO_BLAKE2],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "KIROCREW_HOME": str(tmp_path / "crew")},
        cwd=tmp_path,
        timeout=default_timeout(),
    )
    # Docstrings are dropped, the start is not a staged one, and nothing builds an image.
    assert result.stdout.splitlines()[-1:] == ["True False None"], result.stderr[-2000:]


@whole_gateway
def test_the_gateway_holds_the_same_modules_with_and_without_the_image(tmp_path) -> None:
    deadline = time.monotonic() + default_timeout()
    image = tmp_path / "gateway.image"
    first = _child(image, "build", tmp_path, deadline)
    assert first["served"] == 0 and image.is_file()
    second = _child(image, "use", tmp_path, deadline)
    assert second["served"] > 3000
    assert second["modules"] == first["modules"]
    # One at a time, in the order of the first start: every module loads by its own name,
    # also those of an import cycle, and the statements after it find nothing else to load.
    third = _child(image, "steps", tmp_path, deadline)
    assert third["steps"] > 1000 and third["served"] == second["served"]
    assert third["modules"] == first["modules"]


#: Another package's entry point: it runs the CLI's ``main``, never this package's own.
_OTHER_ENTRY = """\
import gc, sys
from kiro_crew.cli import main
try:
    main()
except SystemExit:
    pass
from kiro_crew import boot_image
print(boot_image._State.installed, gc.isenabled())
"""


@pytest.mark.parametrize(("command", "says"), [("gateway", "True False"), ("status", "False True")])
def test_a_gateway_that_another_package_starts_uses_the_image(tmp_path, command, says) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _OTHER_ENTRY, command],
        capture_output=True,
        text=True,
        encoding="utf-8",
        # A port nothing can bind ends the command right after its first steps.
        env={**os.environ, "KIROCREW_HOME": str(tmp_path), "KIROCREW_PORT": "70000"},
        cwd=tmp_path,
        timeout=default_timeout(),
    )
    assert result.stdout.splitlines()[-1:] == [says], result.stderr[-2000:]


def test_marshal_of_the_request_survives_the_pipe() -> None:
    key = boot_image._codegen_key(b"re", "a\udc80", re.I.value)
    request = {"codegen": {key: ("re", "a\udc80", re.I.value)}, "python": ("x", 1)}
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- the request this test made
    assert marshal.loads(marshal.dumps(request)) == request
