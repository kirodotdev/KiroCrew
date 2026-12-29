"""Import modules from the archives the Windows desktop build keeps them in.

A Windows install writes, scans and later deletes every file of the app, so ten thousand
small Python files are most of the time an install or an update takes. The build
(``packaging/pack_python_modules.py``) therefore puts the modules nothing opens as files
into two archives, one with this package's modules (inside the package) and one with the
installed packages' (beside them):

* ``<name>.zip`` is a plain zip that any tool can open. Each module's source lies in it
  uncompressed, and beside it the bytecode where the build made some.
* ``<name>.idx`` says where in the zip each module is, so a process that starts reads
  neither the zip's own directory nor, before it needs a module, the zip.

**A module looks as it would unpacked.** ``__file__``, ``__path__`` and the file name in a
traceback name the place the build took it from, ``inspect`` and ``linecache`` get its
source from the loader, ``pkgutil`` lists it, and bytecode the build did not ship is
written to that place's ``__pycache__`` at the first import. Only the file itself is
missing. A module that something opens by path stays a file; the build decides that.

**A real file wins**, as it lies earlier on the path: a package installed over the app, or
a program that lays its own files over it, replaces a module by putting a file there.

**Nothing is kept open.** Each read opens the archive and closes it again, because Windows
does not rename a folder with an open file in it, which is how an update takes this
version's place. An archive that is gone, short or not its index's is no archive: the
import then fails as it does for a missing file.

**A module comes from what lies at its place now**, as a file does. A managed install keeps
one folder per version and may lead the name this process knows its folder by to a newer one
while the process still runs (:func:`_read`).

This runs before anything else, from a ``.pth`` file (``_kirocrew_packed`` is a copy of this
module) or, for an interpreter that only has this package on its path, from
``kiro_crew/__init__``: the standard library's already loaded modules only.
"""

from __future__ import annotations

import marshal
import os
import sys

import _frozen_importlib  # these two hold importlib's own classes, and are loaded already
import _frozen_importlib_external as _external
import _imp

TYPE_CHECKING = False
if TYPE_CHECKING:
    from types import CodeType
    from typing import Any, Iterator

#: First bytes of an index. The number is the format's version.
MAGIC = b"KCPACKEDMODULES\x00\x01"
#: The archives of a folder of packages: the package whose modules one holds ("" for all
#: others), and the archive's place in that folder without its suffix.
ARCHIVES = {"kiro_crew": os.path.join("kiro_crew", "_packed_modules"), "": "_kirocrew_packed"}

#: ``(is a package, source offset, source length, code offset, code length, source's
#: CRC-32)``; a code length of 0 says that the build shipped no bytecode for the module.
if TYPE_CHECKING:
    _Row = tuple[bool, int, int, int, int, int]


def _stamp(stream: "Any") -> "tuple[int, int]":
    """What tells an open archive from one that took its place, also of the same size."""
    status = os.fstat(stream.fileno())
    return status.st_size, status.st_mtime_ns


class Archive:
    """One zip and its index. Made by :meth:`open`; every method may be called from
    several threads."""

    def __init__(
        self, path: str, stamp: "tuple[int, int]", header: "dict[str, Any]", rows: bytes
    ) -> None:
        self.path = path
        #: Whether the archive's bytecode is this interpreter's.
        self.has_code = header["python"] == _external.MAGIC_NUMBER and not sys.flags.optimize
        self._stamp = stamp
        self._folders: dict[str, tuple[int, int]] = header["folders"]
        self._rows = rows

    @classmethod
    def open(cls, stem: str) -> "Archive | None":
        """The archive ``<stem>.zip``, or ``None`` when there is no whole one."""
        try:
            with open(stem + ".idx", "rb") as stream:
                raw = stream.read()
            if not raw.startswith(MAGIC):
                return None
            start = len(MAGIC) + 4
            end = start + int.from_bytes(raw[len(MAGIC) : start], "little")
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- it lies beside the code it names and has its trust
            header = marshal.loads(raw[start:end])
            with open(stem + ".zip", "rb", buffering=0) as stream:
                stamp = _stamp(stream)
            if stamp[0] != header["size"]:
                return None
            return cls(stem + ".zip", stamp, header, raw[end:])
        except (OSError, EOFError, ValueError, TypeError, KeyError):
            return None

    def folder(self, name: str) -> "dict[str, _Row] | None":
        """The modules of one folder, by the last part of their name."""
        at = self._folders.get(name)
        if at is None:
            return None
        # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- as in open()
        return marshal.loads(self._rows[at[0] : at[0] + at[1]])

    def has_folder(self, name: str) -> bool:
        return name in self._folders

    def read(self, offset: int, length: int) -> bytes:
        """The stored bytes at *offset*. Raises ``OSError`` when they are not there, also
        when another archive lies at this place by now."""
        with open(self.path, "rb", buffering=0) as stream:
            if _stamp(stream) == self._stamp:
                stream.seek(offset)
                data = stream.read(length)
                if len(data) == length:
                    return data
        raise OSError("it is not the archive its index was made for")

    def source(self, row: "_Row") -> bytes:
        return self.read(row[1], row[2])

    def code(self, row: "_Row") -> "CodeType | None":
        """The module's shipped code, or ``None`` when this process has to compile it."""
        if not row[4] or not self.has_code:
            return None
        # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- as in open()
        return marshal.loads(self.read(row[3], row[4]))


def _stats(row: "_Row") -> "dict[str, Any]":
    return {"mtime": row[5], "size": row[2]}


def teach_linecache() -> None:
    """Have ``linecache``, once this process has it, read a packed module's lines by the
    module's file name, as it reads a file's.

    It asks the loader of the module a function says it belongs to. That is another one
    where a package gives its functions a new home (``httpx.get`` is defined in
    ``httpx/_api.py``, and half of this package's modules are bound into a facade), and a
    traceback would show that module's lines. Called as packed modules load, because the
    interpreter's start must not wait for ``linecache``.
    """
    global _taught
    linecache = None if _taught else sys.modules.get("linecache")
    updatecache = getattr(linecache, "updatecache", None)
    if linecache is None or updatecache is None:  # not there, or half loaded
        return
    _taught = True

    def packed_first(filename: str, module_globals: "dict[str, Any] | None" = None) -> "list[str]":
        try:
            found = None if os.path.exists(filename) else source(filename)
        except (OSError, TypeError, ValueError):
            found = None
        if found is None:
            return updatecache(filename, module_globals)
        lines = _external.decode_source(found).splitlines(keepends=True)
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        linecache.cache[filename] = len(found), None, lines, filename
        return lines

    linecache.updatecache = packed_first  # type: ignore[attr-defined]


_taught = False  # process-cache-ok: set only once this process imports from an archive, as _roots


def _uncaught(kind: "Any", error: "Any", trace: "Any") -> None:
    """``sys.excepthook``: print an error nobody caught as the interpreter does, with the
    lines of packed modules. The interpreter looks for a file, and prints none."""
    if sys.stderr is None:  # closed: traceback would write to stdout, a tool server's channel
        return
    try:
        import traceback

        teach_linecache()
        traceback.print_exception(kind, error, trace)
    except BaseException:  # noqa: BLE001 - the process ends on *error*, not on its report
        sys.__excepthook__(kind, error, trace)


class PackedLoader(_external.SourceFileLoader):
    """A source loader whose source, and often its bytecode, come from an archive."""

    def __init__(self, name: str, path: str, archive: Archive, row: "_Row") -> None:
        super().__init__(name, path)
        self.archive, self.row = archive, row

    def get_data(self, path: str) -> bytes:
        mine = path == self.path
        data = _read(path, self.archive, self.row, Archive.source) if mine else None
        return super().get_data(path) if data is None else data

    def path_stats(self, path: str) -> "dict[str, Any]":
        # What a cached bytecode file is compared with. An archive has no time of its own to
        # give, and one laid over another must not find that one's bytecode good.
        return _stats(self.row) if path == self.path else dict(super().path_stats(path))

    def get_code(self, fullname: str) -> "CodeType | None":
        teach_linecache()
        try:
            code = _read(self.path, self.archive, self.row, Archive.code)
            if code is None:
                return super().get_code(fullname)
        except (OSError, EOFError, ValueError, TypeError) as exc:
            raise ImportError(
                f"cannot read {fullname} from {self.archive.path}: {exc}",
                name=fullname,
                path=self.path,
            ) from exc
        _imp._fix_co_filename(code, self.path)  # type: ignore[attr-defined]
        return code


#: What an ordinary folder's finder looks for, in Python's own order.
_FILE_LOADERS = (
    (_external.ExtensionFileLoader, _imp.extension_suffixes()),
    (_external.SourceFileLoader, _external.SOURCE_SUFFIXES),
    (_external.SourcelessFileLoader, _external.BYTECODE_SUFFIXES),
)


class _FileFinderByMro(type):
    """Puts ``FileFinder`` into the ``__mro__`` of :class:`PackedFinder`, not its ``__bases__``.

    Two libraries choose what to do with a finder by its class. ``pkg_resources`` (setuptools
    before 82, which an app may bring along) sees a folder's packages only when the
    ``__mro__`` has that class. ``pkgutil`` goes by the ``__bases__``, and of a ``FileFinder``
    it lists the folder itself, where packed modules are not; of any other finder it asks
    ``iter_modules``. Telling ``pkgutil`` instead would need it loaded at every start.
    """

    def mro(cls) -> "list[type]":
        return [cls, _external.FileFinder, object]


class PackedFinder(metaclass=_FileFinderByMro):
    """Finds the modules of one folder: its files first, then what the archive holds of it."""

    path: str

    def __init__(self, path: str, archive: Archive, name: str) -> None:
        _external.FileFinder.__init__(self, path, *_FILE_LOADERS)  # type: ignore[arg-type]
        self._archive, self._name = archive, name
        self._rows = archive.folder(name) or {}

    def find_spec(self, fullname: str, target: "Any" = None) -> "Any":
        spec = _external.FileFinder.find_spec(self, fullname, target)  # type: ignore[arg-type]
        if spec is not None and spec.loader is not None:
            return spec
        tail = fullname.rpartition(".")[2]
        row = self._rows.get(tail)
        folder = os.path.join(self.path, tail)
        if row is None:
            inner = os.path.join(self._name, os.path.normcase(tail))
            if spec is None and self._archive.has_folder(inner):
                # A part of a namespace package of which no file is left on the disk.
                spec = _frozen_importlib.ModuleSpec(fullname, None, is_package=True)
                spec.submodule_search_locations = [folder]
            return spec
        path = os.path.join(folder, "__init__.py") if row[0] else folder + ".py"
        return _external.spec_from_file_location(
            fullname,
            path,
            loader=PackedLoader(fullname, path, self._archive, row),
            submodule_search_locations=[folder] if row[0] else None,
        )

    def iter_modules(self, prefix: str = "") -> "Iterator[tuple[str, bool]]":
        """What ``pkgutil.iter_modules`` lists: files and archive as one folder."""
        import pkgutil

        listed = {name: row[0] for name, row in self._rows.items()}
        listed.update(pkgutil.iter_importer_modules(_external.FileFinder(self.path)))  # type: ignore[attr-defined]
        for name in sorted(listed):
            yield prefix + name, listed[name]


if TYPE_CHECKING:
    _Roots = dict[str, tuple[str, dict[str, Archive | None]]]

#: Each folder of packages this process was told of (:func:`install`), as :func:`_normal`
#: writes it: its name as it was given, by which its archives are opened, because a folder
#: can tell upper from lower case on Windows too, and those that were asked for so far.
_roots: "_Roots" = {}  # process-cache-ok: empty where no tree is packed, as in a test run


def _normal(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _holds_archives(path: str) -> bool:
    """Whether *path*, an entry of ``sys.path``, is a folder of packages that were packed."""
    return path in sys.path and os.path.isfile(os.path.join(path, ARCHIVES[""] + ".idx"))


def _located(folder: str) -> "tuple[Archive, str] | None":
    """The archive that may hold *folder* (as :func:`_normal` writes it), and its name there."""
    for root, (named, opened) in _roots.items():
        if folder != root and not folder.startswith(root + os.sep):
            continue
        name = folder[len(root) + 1 :]
        package = name.partition(os.sep)[0]
        if package not in ARCHIVES:
            package = ""
        if package not in opened:
            opened[package] = Archive.open(os.path.join(named, ARCHIVES[package]))
        archive = opened[package]
        return None if archive is None else (archive, name)
    return None


def _hook(path: str) -> PackedFinder:
    if path:
        folder = _normal(path)
        if folder not in _roots and _holds_archives(path):
            install(path)
        located = _located(folder)
        if located is not None and located[0].has_folder(located[1]):
            return PackedFinder(path, *located)
    raise ImportError("no packed modules", path=path)


def install(packages: str) -> None:
    """Import the packed modules of the folder *packages* from now on.

    One folder can be on ``sys.path`` under two names: an app folder moved to another disk
    and linked, a short Windows name, a ``PYTHONPATH`` that names what the link leads to. A
    package whose first part is a file is found under the first of them, and its modules are
    looked for there. So each entry of ``sys.path`` that holds the archives is served under
    its own name (:func:`_hook`).
    """
    root = _normal(packages)
    if root in _roots:
        return
    _roots[root] = os.path.abspath(packages), {}
    if _hook not in sys.path_hooks:
        sys.path_hooks.insert(0, _hook)
        if sys.excepthook is sys.__excepthook__:
            sys.excepthook = _uncaught
    for path in list(sys.path_importer_cache):  # looked at before this was known
        if (_normal(path) + os.sep).startswith(root + os.sep) or _holds_archives(path):
            del sys.path_importer_cache[path]


def archive_paths(packages: str) -> "list[str]":
    """Where the archives of the folder *packages* lie, whether or not there are any."""
    return [os.path.join(packages, f"{stem}.zip") for stem in ARCHIVES.values()]


def in_use() -> bool:
    """Whether this process imports from archives."""
    return bool(_roots)


def _find(path: str) -> "tuple[Archive, _Row] | None":
    """Where the archives hold the module whose file would be *path*."""
    if not _roots or not path.endswith(".py"):
        return None
    folder, leaf = os.path.split(path)
    if leaf == "__init__.py":
        folder, leaf = os.path.split(folder)
    else:
        leaf = leaf[: -len(".py")]
    located = _located(_normal(folder))
    if located is None:
        return None
    row = (located[0].folder(located[1]) or {}).get(leaf)
    if row is None or row[0] != path.endswith("__init__.py"):
        return None
    return located[0], row


def _read(path: str, archive: Archive, row: "_Row", what: "Any") -> "Any":
    """*what* (``Archive.source`` or ``Archive.code``) of the module whose file would be
    *path* and which *archive* held at *row*, or ``None`` when it is a file by now.

    Looks again once, and only for a whole archive that took the other one's place. One that
    is damaged or gone stays the one this process knows, so that each module of it fails
    with what is wrong and not as one that was never there.
    """
    try:
        return what(archive, row)
    except OSError:
        if os.path.isfile(path):
            return None
        _follow(archive)
        now = _find(path)
        if now is None:
            raise
        return what(*now)


def _follow(old: Archive) -> None:
    """Have this process use the archive that took the place of *old*, if a whole one did.

    Several threads may come here at once. Each puts a whole archive in place of the old
    one, and one that still reads by the old one's rows comes here itself.
    """
    new = Archive.open(old.path[: -len(".zip")])
    if new is None:
        return
    for _, opened in list(_roots.values()):
        for package, archive in list(opened.items()):
            if archive is not None and archive.path == new.path:
                opened[package] = new
    for path, finder in list(sys.path_importer_cache.items()):
        if isinstance(finder, PackedFinder) and finder._archive.path == new.path:
            sys.path_importer_cache.pop(path, None)  # it lists the old one's modules


def source(path: str) -> "bytes | None":
    """The packed source of the module whose file would be *path*, or ``None`` when the
    archives do not hold it. For a reader of a module's source that found no file."""
    found = _find(path)
    return None if found is None else _read(path, *found, Archive.source)


def stats(path: str) -> "dict[str, Any] | None":
    """What :meth:`PackedLoader.path_stats` says of that module, or ``None``."""
    found = _find(path)
    return None if found is None else _stats(found[1])


def packed_in(folder: str) -> "list[str]":
    """The names of the modules the archives hold of *folder*."""
    located = _located(_normal(folder))
    return [] if located is None else list(located[0].folder(located[1]) or ())
