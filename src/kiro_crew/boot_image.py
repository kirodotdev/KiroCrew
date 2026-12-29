"""Load the gateway's modules from one file, the boot image.

A gateway start imports about 5,000 modules. Each one costs a directory lookup, a
``stat`` and the open and read of its own ``.pyc``, then :mod:`kiro_crew.docstring_drop`
walks its code; on Windows, and on any host whose file cache is cold, that is most of
the start. The boot image is one file with the code objects of every module the last
start loaded, already without docstrings and in load order, so a start reads it front
to back. It also holds the two results the module bodies compute most often: the
compiled methods of each dataclass and the compiled form of each regular expression, and
the order in which that start's modules finished until it was ready
(:func:`modules_until_ready`).

**It is a cache, never a source.** An entry is used only while its source file has the
size and modification time it was built from, the rule a ``.pyc`` follows, and while its
directory is unchanged, so a module that moved is looked up again. Anything else (no
image, another Python, a short or foreign file, one changed module, an error while
reading) falls through to the import Python would have made. Top-level modules are always
looked up on ``sys.path`` first; the image then supplies only their code.

**Where it lives.** ``<package>/__pycache__``, beside the ``.pyc`` files the gateway
already runs. Writing there takes the rights that writing those files takes: a packaged
install seals the whole package directory read-only for every sandboxed child
(``sandbox_tiers.install_root_targets_for``). It is never placed in the data home, and
:func:`writable_path` answers ``None`` where Python itself must not write bytecode.

**Who writes it.** The gateway, after it is ready (:func:`refresh`), from a low-priority
child that runs ``boot_image_fill.py``. The gateway only names the modules, the dataclass
texts and the patterns it had to make itself; a pattern or text is named only when a
module body produced it, so nothing built from user data reaches the file.

``KIROCREW_BOOT_IMAGE=0`` turns the image off for one process. Standard library only:
this runs before the package's dependencies are known to exist.
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib.machinery
import marshal
import mmap
import os
import re
import sys
import threading
import types
from importlib.util import MAGIC_NUMBER
from typing import Any, Iterator

import _imp

from kiro_crew import boot_prefetch, docstring_drop, packed_modules

try:
    from _blake2 import blake2b  # hashlib's own, without the OpenSSL libraries hashlib loads
except ImportError:
    # A Python built without it, or a distribution's Python on a host in FIPS mode. The rest
    # of a start imports this module too, so it only means that there is no image.
    blake2b = None  # type: ignore[assignment, misc]

#: First bytes of the file. The number is the format's version.
MAGIC = b"KCBOOTIMAGE\x00\x02\r\n\x00"
_ENV = "KIROCREW_BOOT_IMAGE"

#: Modules whose code must follow the tree they are in, not the image: packaging rewrites
#: ``_build_info.py`` after the rest of the tree is final.
EXCLUDED = frozenset({"kiro_crew._build_info"})

#: A start that had to make more than this many modules, or codegen results, itself is
#: worth one new image. Below it, a source checkout with a few edited files keeps its own.
_REFRESH_MODULES = 25
_REFRESH_CODEGEN = 400

_PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_PARENT = os.path.dirname(_PACKAGE_DIR)


def _codegen_key(kind: bytes, text: "str | bytes", flags: int = 0) -> bytes:
    """The image's key for one dataclass text or one pattern."""
    raw = text.encode("utf-8", "surrogatepass") if isinstance(text, str) else text
    tag = kind + (b"s" if isinstance(text, str) else b"b") + flags.to_bytes(4, "little")
    return blake2b(raw, digest_size=16, person=tag[:16]).digest()


def source_digest(source: bytes) -> bytes:
    """What a sealed image keeps of the source a module's code was made from."""
    return blake2b(source, digest_size=16).digest()


def python_identity() -> tuple[Any, ...]:
    """What the code objects and the compiled patterns depend on besides their text."""
    return (
        sys.implementation.cache_tag,
        sys.hexversion,
        MAGIC_NUMBER,
        re._compiler._sre.MAGIC,  # type: ignore[attr-defined]
        sys.flags.optimize,
        sys.platform,
    )


def image_path() -> str:
    """Where this interpreter's image is read from."""
    return os.path.join(
        _PACKAGE_DIR, "__pycache__", f"gateway-boot.{sys.implementation.cache_tag}.image"
    )


def writable_path() -> str | None:
    """:func:`image_path` when this process may write it, else ``None``.

    ``None`` where Python writes no bytecode beside its sources: a signed or bundled app
    (a new file breaks its seal), a redirected ``pycache_prefix``, ``-B``, and a package
    directory this account cannot write.
    """
    if sys.dont_write_bytecode or sys.pycache_prefix:
        return None
    from kiro_crew.platform_compat_bundle import is_bundled_interpreter

    if is_bundled_interpreter():
        return None
    path = image_path()
    folder = os.path.dirname(path)
    return path if os.access(folder if os.path.isdir(folder) else _PACKAGE_DIR, os.W_OK) else None


def maker_stamps() -> list[tuple[str, int, int]]:
    """The files that decide what an image holds, as they are on disk now."""
    out = []
    for leaf in ("boot_image.py", "boot_image_fill.py", "docstring_drop.py"):
        st = os.stat(os.path.join(_PACKAGE_DIR, leaf))
        out.append((leaf, st.st_mtime_ns, st.st_size))
    return out


def search_roots() -> list[str]:
    """The directories an imaged module may come from: this package's parent, the
    standard library and the installed packages. An app's own code is never imaged."""
    import sysconfig

    names = ("stdlib", "platstdlib", "purelib", "platlib")
    found = [_PACKAGE_PARENT, *(sysconfig.get_path(n) or "" for n in names)]
    return list(dict.fromkeys(os.path.normpath(p) for p in found if p))


def _root_prefixes() -> tuple[str, ...]:
    return tuple(os.path.join(root, "") for root in search_roots())


class _Entry:
    """One module of the image; ``folder`` is the directory its name was looked up in."""

    __slots__ = ("offset", "length", "folder", "path", "is_package", "mtime_ns", "size")

    def __init__(self, row: tuple[int, int, int, str, bool, int, int], folders: list[str]):
        self.offset, self.length, folder, leaf, self.is_package, self.mtime_ns, self.size = row
        self.folder = folders[folder]
        self.path = os.path.join(self.folder, leaf)


class _ImageFile:
    """The bytes of an image, each read with one ``pread`` and never through a mapping.

    On a network file system another machine can delete or replace the file while this
    process reads it. A mapped page that is gone then ends the process with ``SIGBUS``; a
    read fails or comes back short, and the import goes to the module's own file.
    """

    def __init__(self, path: str) -> None:
        self._fd = os.open(path, os.O_RDONLY)
        self.size = os.fstat(self._fd).st_size

    def read(self, start: int, length: int) -> bytes:
        return os.pread(self._fd, length, start)

    def read_ahead(self) -> None:
        # Asks for the pages and touches none of them.
        with mmap.mmap(self._fd, 0, access=mmap.ACCESS_READ) as pages:
            pages.madvise(mmap.MADV_WILLNEED)

    def close(self) -> None:
        """The file closes with its last reader: a number closed under a read in another
        thread could already name another file."""

    def __del__(self) -> None:
        with contextlib.suppress(AttributeError, OSError):
            os.close(self._fd)


class _MappedImageFile:
    """The same on Windows, which has no ``pread``. A mapped file cannot be deleted or
    replaced there."""

    def __init__(self, path: str) -> None:
        with open(path, "rb") as stream:
            self._view = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
        self.size = len(self._view)
        self._path = path

    def read(self, start: int, length: int) -> bytes:
        return self._view[start : start + length]  # ValueError once another thread closed it

    def read_ahead(self) -> None:
        if boot_prefetch.started:  # it reads this file too, since the start's first line
            return
        path = self._path

        def warm() -> None:
            chunk = bytearray(1 << 20)
            try:
                with open(path, "rb", buffering=0) as stream:
                    while stream.readinto(chunk):
                        pass
            except OSError:
                pass

        threading.Thread(target=warm, name="kc-boot-image-read", daemon=True).start()

    def close(self) -> None:
        self._view.close()


class BootImage:
    """An open, validated image. Safe from several threads: a read copies its bytes in one
    step, and nothing waits for a lock while Python code (a finalizer's import) can run."""

    def __init__(
        self, file: "_ImageFile | _MappedImageFile", header: dict[str, Any], base: int
    ) -> None:
        self._file: _ImageFile | _MappedImageFile | None = file
        self._base = base
        #: ``True`` for an image a build made for a tree that is only ever replaced whole.
        self.sealed = bool(header["sealed"])
        #: Of a sealed image, :func:`source_digest` of each module's file. No start reads
        #: it: ``packaging/build_boot_image.py --check`` does, before the tree ships.
        self.sources: dict[str, bytes] = header["sources"]
        folders = [
            path if os.path.isabs(path) else os.path.normpath(os.path.join(_PACKAGE_PARENT, path))
            for path, _mtime in header["folders"]
        ]
        self._folder_mtimes = dict(zip(folders, (m for _path, m in header["folders"])))
        self._folder_state: dict[str, bool] = {}
        self._listings: dict[str, dict[str, tuple[int, int]]] | None = (
            {} if sys.platform == "win32" else None
        )
        self._rows: dict[str, tuple[Any, ...]] = header["modules"]
        self._folders = folders
        #: Modules the build could not store: a start that makes them itself is no news.
        self.left_out = frozenset(header["left_out"])
        #: What the start that made this image had loaded when it was ready, in the order
        #: the modules finished: each one after those its body imports.
        self.until_ready: list[str] = header["until_ready"]
        self.codegen: dict[bytes, tuple[int, int]] = header["codegen"]
        self.served: set[str] = set()
        self.used_codegen: set[bytes] = set()

    @classmethod
    def open(cls, path: str) -> "BootImage | None":
        """The image at *path*, or ``None`` when this process cannot use it."""
        try:
            file = _MappedImageFile(path) if sys.platform == "win32" else _ImageFile(path)
        except (OSError, ValueError):
            return None
        try:
            start = len(MAGIC) + 16
            prefix = file.read(0, start)
            header_length = int.from_bytes(prefix[len(MAGIC) : len(MAGIC) + 8], "little")
            total = int.from_bytes(prefix[len(MAGIC) + 8 :], "little")
            if prefix[: len(MAGIC)] != MAGIC or file.size != total:
                raise ValueError("not a complete image of this format")
            # With a cold file cache each blob would otherwise be one small read the start
            # waits for.
            file.read_ahead()
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- the image lies beside the .pyc files and has their trust
            header = marshal.loads(file.read(start, header_length))
            if header["python"] != python_identity():
                raise ValueError("another Python")
            if header["sealed"]:
                from kiro_crew.platform_compat_bundle import is_bundled_interpreter

                # Only the desktop app's tree is replaced whole. Anywhere else a sealed
                # image would hide every edit and every pull, for good.
                if not is_bundled_interpreter():
                    raise ValueError("sealed for another kind of install")
            elif header["made_by"] != maker_stamps():
                raise ValueError("made by other code")
            return cls(file, header, start + header_length)
        except Exception:  # noqa: BLE001 - a cache that cannot be used is no cache
            file.close()
            return None

    def entry(self, name: str) -> _Entry | None:
        row = self._rows.get(name)
        return None if row is None else _Entry(row, self._folders)  # type: ignore[arg-type]

    def folder_unchanged(self, folder: str) -> bool:
        """Whether *folder* has the entries it had: a name still resolves as it did."""
        if self.sealed:
            return True
        known = self._folder_state.get(folder)
        if known is None:
            try:
                known = os.stat(folder).st_mtime_ns == self._folder_mtimes.get(folder)
            except OSError:
                known = False
            self._folder_state[folder] = known
        return known

    def is_fresh(self, entry: _Entry) -> bool:
        """Whether *entry*'s source is the file it was built from."""
        return self.sealed or self._stat(entry.path) == (entry.mtime_ns, entry.size)

    def may_import_early(self, name: str) -> bool:
        """Whether *name* is still the module :attr:`until_ready` lists. A sealed tree holds
        what it held, also a module the image names without its code (``_build_info``)."""
        entry = self.entry(name)
        return self.sealed if entry is None else self.is_fresh(entry)

    def _stat(self, path: str) -> tuple[int, int] | None:
        if self._listings is None:
            try:
                st = os.stat(path)
            except OSError:
                return None
            return st.st_mtime_ns, st.st_size
        # A Windows ``stat`` opens the file, about the cost of the read this saves; one
        # listing answers for the whole directory until the start is over.
        folder, leaf = os.path.split(path)
        listing = self._listings.get(folder)
        if listing is None:
            listing = {}
            try:
                with os.scandir(folder) as rows:
                    for row in rows:
                        if row.name.endswith(".py"):
                            st = row.stat(follow_symlinks=False)
                            listing[row.name] = (st.st_mtime_ns, st.st_size)
            except OSError:
                pass
            self._listings[folder] = listing
        return listing.get(leaf)

    def forget_folders(self) -> None:
        """Look at the files themselves again: what was read of a folder is getting old."""
        self._folder_state.clear()
        self._listings = None

    def raw(self, offset: int, length: int) -> bytes:
        """The stored bytes at *offset*. Raises when the image is closed or short."""
        file = self._file
        if file is None:
            raise OSError("the boot image is closed")
        data = file.read(self._base + offset, length)
        if len(data) != length:
            raise EOFError("the boot image is short")
        return data

    def codegen_value(self, key: bytes) -> Any:
        """The stored result for *key*, or ``None``."""
        at = self.codegen.get(key)
        if at is None:
            return None
        try:
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- the image lies beside the .pyc files and has their trust
            value = marshal.loads(self.raw(*at))
        except (OSError, EOFError, ValueError, TypeError):
            return None
        self.used_codegen.add(key)
        return value

    def close(self) -> None:
        """Release the file: Windows cannot replace one that is mapped."""
        file, self._file = self._file, None
        if file is not None:
            file.close()


class _ImageLoader(docstring_drop._Loader):
    """A source loader whose code comes from the image, and from the file when it cannot."""

    entry: _Entry
    image: BootImage

    def get_code(self, fullname: str) -> types.CodeType | None:
        if packed_modules.in_use():
            packed_modules.teach_linecache()
        try:
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- the image lies beside the .pyc files and has their trust
            code = marshal.loads(self.image.raw(self.entry.offset, self.entry.length))
            if not isinstance(code, types.CodeType):
                raise TypeError(fullname)
        except (OSError, EOFError, ValueError, TypeError):
            if fullname.startswith("kiro_crew."):
                return super().get_code(fullname)
            # Only this package may lose its docstrings.
            return importlib.machinery.SourceFileLoader.get_code(self, fullname)
        # The facades rebind a function by comparing its code's file name with the
        # module's; an image may have been built under another path.
        _imp._fix_co_filename(code, self.path)  # type: ignore[attr-defined]
        self.image.served.add(fullname)
        return code

    def get_data(self, path: str) -> bytes:
        try:
            return super().get_data(path)
        except FileNotFoundError:
            # A traceback, or a start that cannot read the image: a desktop build keeps the
            # source of most modules in an archive.
            source = packed_modules.source(path)
            if source is None:
                raise
            return source

    def path_stats(self, path: str) -> dict[str, Any]:
        try:
            return dict(super().path_stats(path))
        except FileNotFoundError:
            stats = packed_modules.stats(path)
            if stats is None:
                raise
            return stats


def _image_loader(image: BootImage, name: str, entry: _Entry) -> _ImageLoader:
    loader = _ImageLoader(name, entry.path)
    loader.entry, loader.image = entry, image
    return loader


#: The path finder's own loaders of a module that has a source.
_SOURCE_LOADERS = (importlib.machinery.SourceFileLoader, packed_modules.PackedLoader)


class _Finder:
    """Finds the modules of one open image; ``None`` hands the name to the next finder."""

    def __init__(self, image: BootImage) -> None:
        self.image = image

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        entry = self.image.entry(name)
        if entry is None or name in EXCLUDED:
            return None
        if not self.image.is_fresh(entry):
            return None
        if path is not None and self._resolves_as_before(path, entry):
            return self._spec(name, entry)
        # A top-level name, or a folder with other entries than it had: Python decides
        # which file the name is, and the image has the code when it is the same one.
        spec = importlib.machinery.PathFinder.find_spec(name, path, target)
        if spec is None or type(spec.loader) not in _SOURCE_LOADERS or spec.origin != entry.path:
            return None
        spec.loader = _image_loader(self.image, name, entry)
        return spec

    def _resolves_as_before(self, path: Any, entry: _Entry) -> bool:
        try:
            return (
                len(path) == 1
                and path[0] == entry.folder
                and self.image.folder_unchanged(entry.folder)
            )
        except TypeError:
            return False

    def _spec(self, name: str, entry: _Entry) -> importlib.machinery.ModuleSpec:
        spec = importlib.machinery.ModuleSpec(
            name,
            _image_loader(self.image, name, entry),
            origin=entry.path,
            is_package=entry.is_package,
        )
        spec.has_location = True
        if entry.is_package:
            assert spec.submodule_search_locations is not None
            spec.submodule_search_locations.append(os.path.dirname(entry.path))
        return spec

    def invalidate_caches(self) -> None:
        self.image.forget_folders()


#: The flags an imaged pattern may have. ``DEBUG`` prints and ``TEMPLATE`` warns while
#: they compile, and ``LOCALE`` reads the process's locale.
_PATTERN_FLAGS = (re.A | re.I | re.M | re.S | re.U | re.X).value


class _PatternCache(dict):  # type: ignore[type-arg]
    """``re``'s own cache of compiled patterns, answered from the image on a miss.

    ``re`` asks its cache with ``pop`` before it compiles, so the image answers there: a
    pattern it lacks is compiled with no frame of ours in between, and a warning about it
    names the module that holds it.
    """

    def __init__(self, held: dict[Any, Any], codegen: "_Codegen") -> None:
        super().__init__(held)
        self._codegen = codegen

    def pop(self, key: Any, *default: Any) -> Any:
        found = super().pop(key, None)
        if found is None and type(key) is tuple and len(key) == 3:
            found = self._codegen.pattern(*key)
        if found is None:
            if default:
                return default[0]
            raise KeyError(key)
        return found


class _Codegen:
    """Answers ``dataclasses`` and ``re`` from the image, and notes what it lacked."""

    def __init__(self, image: BootImage | None) -> None:
        self.image = image
        self.recording = True
        self.missing: dict[bytes, tuple[str, Any, int]] = {}
        self._roots = _root_prefixes()

    def install(self) -> None:
        dataclasses.exec = self._exec  # type: ignore[attr-defined]
        re._cache = _PatternCache(re._cache, self)  # type: ignore[attr-defined]

    def uninstall(self) -> None:
        self.recording = False
        re._cache = dict(re._cache)  # type: ignore[attr-defined]
        vars(dataclasses).pop("exec", None)

    def _exec(self, source: Any, namespace: Any = None, local: Any = None) -> None:
        """``exec`` as ``dataclasses`` calls it: the text of one method to define."""
        if type(source) is str:
            key = _codegen_key(b"dataclass", source)
            code = self.image.codegen_value(key) if self.image is not None else None
            if not isinstance(code, types.CodeType):
                code = compile(source, "<string>", "exec", dont_inherit=True)
                self._note(key, "dataclass", source, 0)
            source = code
        # nosemgrep: python.lang.security.audit.exec-detected.exec-detected -- text dataclasses made, run as dataclasses runs it
        exec(source, namespace, local)  # noqa: S102

    def pattern(self, kind: Any, text: Any, flags: Any) -> Any:
        """The compiled pattern ``re`` is about to compile, or ``None``."""
        if kind not in (str, bytes) or type(flags) is not int or flags & ~_PATTERN_FLAGS:
            return None
        key = _codegen_key(b"re", text, flags)
        stored = self.image.codegen_value(key) if self.image is not None else None
        if isinstance(stored, tuple) and len(stored) == 5:
            merged, code, groups, groupindex, indexgroup = stored
            return re._compiler._sre.compile(  # type: ignore[attr-defined]
                text, merged, list(code), groups, groupindex, indexgroup
            )
        self._note(key, "re", text, flags)
        return None

    def _note(self, key: bytes, kind: str, text: Any, flags: int) -> None:
        if self.recording and _in_module_body(self._roots):
            self.missing[key] = (kind, text, flags)


def _in_module_body(roots: tuple[str, ...]) -> bool:
    """Whether the caller runs inside the import of a module under *roots*.

    Only such a text or pattern may be written to the image: it comes from code. One
    compiled later can be built from a stored secret or from what a person typed, and an
    app's own module is not the install's code.
    """
    frame: types.FrameType | None = sys._getframe(2)
    file = ""
    while frame is not None:
        name = frame.f_code.co_filename
        if name.startswith("<frozen importlib"):
            return file.startswith(roots)
        file = name
        frame = frame.f_back
    return False


class _State:
    """This process's image, set once by :func:`install`."""

    installed = False
    finder: _Finder | None = None
    codegen: _Codegen | None = None
    already_loaded: frozenset[str] = frozenset()
    at_ready: tuple[str, ...] = ()


def install() -> None:
    """Serve this process's imports from the image from now on (gateway only).

    Also installs the docstring finder, which loads every ``kiro_crew`` module the image
    does not. Never raises: without an image the start is the one Python makes itself.
    """
    docstring_drop.install()
    if _State.installed or not docstring_drop._SUPPORTED or os.environ.get(_ENV) == "0":
        return
    if blake2b is None:  # nothing here can make a key
        return
    _State.installed = True
    _State.already_loaded = frozenset(sys.modules)
    image = BootImage.open(image_path())
    _State.codegen = _Codegen(image)
    _State.codegen.install()
    if image is not None:
        _State.finder = _Finder(image)
        docstring_drop.insert_finder(_State.finder, before=docstring_drop._Finder)


def knows_the_order() -> bool:
    """Whether :func:`modules_until_ready` has anything to say in this process."""
    return _State.finder is not None and bool(_State.finder.image.until_ready)


def modules_until_ready() -> Iterator[str]:
    """What this start still has to import until it is ready, for one that imports a module
    at a time: each name comes after the modules its own body imports, so an import of it
    runs little more than that body. Empty without an image.

    The order is a hint, never a source. A module this process has, or whose file is not
    the one the image was built from, is left out here and loads when an import statement
    asks for it. Asked as the start goes on, so it also skips what loaded meanwhile. A
    module that must load in a setting of its own comes first: numpy, with one thread
    (:mod:`kiro_crew.numpy_blas_pool`).
    """
    if _State.finder is None:
        return
    image = _State.finder.image
    for name in image.until_ready:
        package = name.rpartition(".")[0]
        # An import of a submodule runs its package first, with all the package imports.
        # The package's own name comes later, once what it needs from elsewhere is there.
        if name in sys.modules or (package and package not in sys.modules):
            continue
        if image.may_import_early(name):
            yield name


def start_is_ready() -> None:
    """The start is over for whoever waits for it: what it loaded so far is what
    :func:`modules_until_ready` names for the next one."""
    # The import system moves each module to the end of ``sys.modules`` as its body ends.
    _State.at_ready = tuple(sys.modules)


def start_is_serving() -> None:
    """The big imports are done: a module imported from here on is checked on its own, not
    by what its folder held when the start listed it (Windows)."""
    if _State.finder is not None:
        _State.finder.image.forget_folders()


def uninstall() -> None:
    """The start is over: import, ``dataclasses`` and ``re`` work as Python ships them
    again, and the image's file is released. A module it served keeps working."""
    if _State.codegen is not None:
        _State.codegen.uninstall()
    if _State.finder is not None:
        with contextlib.suppress(ValueError):
            sys.meta_path.remove(_State.finder)  # type: ignore[arg-type]
        _State.finder.image.close()


def _imageable_modules() -> list[tuple[str, str, bool]]:
    """``(name, path, is_package)`` of every module this process loaded from a source file
    under :func:`search_roots`, in the order they finished."""
    roots = _root_prefixes()
    out = []
    for name, module in list(sys.modules.items()):
        spec = getattr(module, "__spec__", None)
        if spec is None or spec.name != name or name in EXCLUDED or name == "__main__":
            continue
        if not isinstance(spec.loader, importlib.machinery.SourceFileLoader):
            continue
        path = spec.origin
        if isinstance(path, str) and path.endswith(".py") and path.startswith(roots):
            out.append((name, path, spec.submodule_search_locations is not None))
    return out


def refresh_request() -> dict[str, Any] | None:
    """What a new image needs, or ``None`` when this start's image is good enough.

    Ends the start (:func:`uninstall`), so it is called once.
    """
    codegen = _State.codegen
    if codegen is None:
        return None
    uninstall()
    image, missing = codegen.image, codegen.missing
    if image is not None and image.sealed:
        return None
    modules = _imageable_modules()
    names = {name for name, _path, _kind in modules}
    expected = set(_State.already_loaded)
    if image is not None:
        expected |= image.served | image.left_out
    made_here = len(names - expected)
    if made_here < _REFRESH_MODULES and len(missing) < _REFRESH_CODEGEN:
        return None
    return {
        "python": python_identity(),
        "package_parent": _PACKAGE_PARENT,
        "modules": modules,
        "until_ready": [name for name in _State.at_ready if name in names],
        "codegen": missing,
        "keep_codegen": sorted(image.used_codegen) if image is not None else [],
        "previous": image_path(),
    }


def modules_before_the_image() -> list[str]:
    """The modules this process had when :func:`install` ran, in load order: a start loads
    them from their own files."""
    return [name for name in list(sys.modules) if name in _State.already_loaded]
