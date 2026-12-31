"""Write one boot image (:mod:`kiro_crew.boot_image`), in a child of the gateway.

usage: ``python -s -P -m kiro_crew.boot_image_fill [--sealed] OUT [PID TOKEN]``, with the
marshalled request of :func:`kiro_crew.boot_image.refresh_request` on stdin. ``--sealed`` is for a
desktop build (``packaging/build_boot_image.py``): the tree is final and only ever replaced
whole, so the image is used without looking at its files. It keeps a digest of each file
instead, for that build's ``--check``. That build runs it with
``-X no_debug_ranges``: a traceback keeps its line numbers and loses the ``^^^`` carets,
and the download is a quarter smaller.

It runs outside the sandbox over trees a sandboxed agent may write (``site-packages``, a
source checkout), so it reads each source as the opt-2 compile does
(:func:`kiro_crew.opt2_fill._read`): never through a link, and only a regular file inside
the folder its root names. It compiles that source itself, since a ``.pyc`` can be a second
out of date, and runs no module. A module whose source did not change keeps its bytes from
the previous image. What cannot be stored is named in the image and left to each start. The
exit status is 0 when OUT is a complete image.

It ends within a second of the gateway that PID and TOKEN name
(:func:`kiro_crew.embeddings_child.parent_identity_argv`), without them of the process that
started it. It runs that gateway's Python from that gateway's folder, and whoever removes an
old install after a gateway was killed takes a folder with a process in it for one still in
use.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import marshal
import os
import re
import stat
import sys
import threading
import types
import warnings
from pathlib import Path
from typing import Any, Iterator

from kiro_crew import boot_image, docstring_drop, opt2_fill, packed_modules
from kiro_crew.background_compile import create_exclusive

#: More stored codegen results than this, and those no start used are dropped.
_CODEGEN_LIMIT = 20_000


class _Blobs:
    """The image's body: blobs one after another, each with its place."""

    def __init__(self) -> None:
        self.parts: list[bytes] = []
        self.size = 0

    def add(self, blob: bytes) -> tuple[int, int]:
        at = (self.size, len(blob))
        self.parts.append(blob)
        self.size += len(blob)
        return at


class _Folders:
    """The directories names are looked up in, relative to the package's parent where one
    can be: an image a build made for a relocatable tree keeps working where it lands."""

    def __init__(self, parent: str) -> None:
        self._parent = parent
        self._index: dict[str, int] = {}
        self.rows: list[tuple[str, int]] = []

    def index(self, folder: str) -> int:
        """*folder*'s place, with the time it had before any name in it was looked up."""
        at = self._index.get(folder)
        if at is None:
            at = self._index[folder] = len(self.rows)
            try:
                relative = os.path.relpath(folder, self._parent)
            except ValueError:  # another Windows drive
                relative = folder
            if os.path.normpath(os.path.join(self._parent, relative)) != folder:
                relative = folder
            self.rows.append((relative, self._time(folder)))
        return at

    @staticmethod
    def _time(folder: str) -> int:
        try:
            return os.stat(folder).st_mtime_ns
        except FileNotFoundError:
            if any(packed_modules.packed_in(folder)):
                return 0  # every module of it is packed; a sealed image never compares it
            raise


def _real_roots() -> list[tuple[str, str]]:
    """Each search root as it is spelled and as it resolves, the longest first."""
    roots = sorted(boot_image.search_roots(), key=len, reverse=True)
    return [(os.path.join(root, ""), os.path.realpath(root)) for root in roots]


def _still_names(name: str, path: str, folder: str) -> bool:
    """Whether *name* looked up in *folder* is *path*, and stays so while the folder does.

    A folder beside ``leaf.py`` that is named ``leaf`` becomes the package on the day it
    gets an ``__init__.py``, which changes no time of the folder both are in.
    """
    if not path.endswith("__init__.py") and os.path.isdir(path[: -len(".py")]):
        return False
    spec = importlib.machinery.PathFinder.find_spec(name, [folder])
    return spec is not None and spec.origin == path


def _compiled(name: str, path: str, source: bytes) -> bytes:
    """The code of *source* as the gateway loads it."""
    code = compile(source, path, "exec", dont_inherit=True)
    if name.startswith("kiro_crew.") and name not in docstring_drop.KEEP:
        code = docstring_drop.strip(code)
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
    return marshal.dumps(code)


def _module_row(
    name: str,
    path: str,
    is_package: bool,
    previous: boot_image.BootImage | None,
    folders: _Folders,
    blobs: _Blobs,
    roots: list[tuple[str, str]],
    sources: dict[str, bytes],
) -> tuple[Any, ...] | None:
    """The image's row for one module, its code added to *blobs* and its source's digest to
    *sources*, or ``None`` to leave it to each start. The source's size and time come from the
    file the code was read from."""
    real_root = next((real for prefix, real in roots if path.startswith(prefix)), None)
    if real_root is None:
        return None
    own = os.path.dirname(path)
    folder = os.path.dirname(own) if is_package else own
    at = folders.index(folder)
    if "." in name and not _still_names(name, path, folder):
        return None
    packed = None if os.path.lexists(path) else packed_modules.source(path)
    if packed is not None:  # a desktop build's archive, final when this runs
        sources[name] = boot_image.source_digest(packed)
        leaf = os.path.relpath(path, folder)
        return (*blobs.add(_compiled(name, path, packed)), at, leaf, is_package, 0, len(packed))
    st = os.lstat(path)
    entry = previous.entry(name) if previous is not None else None
    if (
        previous is not None
        and entry is not None
        and entry.path == path
        and (entry.mtime_ns, entry.size) == (st.st_mtime_ns, st.st_size)
        and stat.S_ISREG(st.st_mode)
    ):
        blob = previous.raw(entry.offset, entry.length)
    else:
        read = opt2_fill._read(path, real_root)
        if isinstance(read, str):
            print(f"boot image: left out {read}", file=sys.stderr)
            return None
        source, st = read
        blob = _compiled(name, path, source)
        sources[name] = boot_image.source_digest(source)
    after = os.lstat(path)
    if (after.st_mtime_ns, after.st_size) != (st.st_mtime_ns, st.st_size):
        return None
    leaf = os.path.relpath(path, folder)
    return (*blobs.add(blob), at, leaf, is_package, st.st_mtime_ns, st.st_size)


def _modules(
    request: dict[str, Any], previous: boot_image.BootImage | None
) -> Iterator[tuple[str, str, bool, bool]]:
    """``(name, path, is_package, this_start)``: the modules this start loaded, then those
    only an earlier start did (a home with another channel or app set)."""
    named = set()
    for name, path, is_package in request["modules"]:
        named.add(name)
        yield name, path, is_package, True
    if previous is not None:
        for name in previous._rows:
            entry = previous.entry(name)
            if name not in named and entry is not None and previous.is_fresh(entry):
                yield name, entry.path, entry.is_package, False


def _regex_arguments(pattern: str | bytes, flags: int) -> tuple[Any, ...] | None:
    """The arguments ``re`` passes to its C compiler for *pattern*."""
    compiler: Any = re._compiler  # type: ignore[attr-defined]
    real = compiler._sre
    taken: list[tuple[Any, ...]] = []

    def compile_(_pattern: Any, merged: Any, code: Any, groups: Any, names: Any, order: Any) -> Any:
        taken.append(
            (int(merged), tuple(int(c) for c in code), int(groups), dict(names), tuple(order))
        )
        return real.compile(_pattern, merged, code, groups, names, order)

    compiler._sre = types.SimpleNamespace(
        **{name: getattr(real, name) for name in dir(real) if not name.startswith("__")}
        | {"compile": compile_}
    )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # a pattern that warns must keep warning
            compiler.compile(pattern, flags)
    except Exception:  # noqa: BLE001 - the next start compiles it and says so
        return None
    finally:
        compiler._sre = real
    return taken[-1] if taken else None


def _codegen_blob(kind: str, text: Any, flags: int) -> bytes | None:
    if kind == "dataclass":
        try:
            # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
            return marshal.dumps(compile(text, "<string>", "exec", dont_inherit=True))
        except (SyntaxError, ValueError):
            return None
    arguments = _regex_arguments(text, flags)
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
    return None if arguments is None else marshal.dumps(arguments)


def _codegen(
    request: dict[str, Any], previous: boot_image.BootImage | None, blobs: _Blobs
) -> dict[bytes, tuple[int, int]]:
    out: dict[bytes, tuple[int, int]] = {}
    for key, (kind, text, flags) in request["codegen"].items():
        blob = _codegen_blob(kind, text, flags)
        if blob is not None:
            out[key] = blobs.add(blob)
    if previous is not None:
        used = set(request["keep_codegen"])
        everything = len(previous.codegen) + len(out) <= _CODEGEN_LIMIT
        for key, at in previous.codegen.items():
            if key not in out and (everything or key in used):
                out[key] = blobs.add(previous.raw(*at))
    return out


def build(request: dict[str, Any], *, sealed: bool = False) -> bytes:
    """The bytes of the image *request* describes."""
    made_by = boot_image.maker_stamps()
    previous = None if sealed else boot_image.BootImage.open(request["previous"])
    importlib.invalidate_caches()
    blobs, folders, rows = _Blobs(), _Folders(request["package_parent"]), {}
    sources: dict[str, bytes] = {}
    left_out, roots = [], _real_roots()
    try:
        for name, path, is_package, this_start in _modules(request, previous):
            try:
                row = _module_row(name, path, is_package, previous, folders, blobs, roots, sources)
            except Exception as exc:  # noqa: BLE001 - one bad file never ends the build
                print(f"boot image: left out {name}: {type(exc).__name__}", file=sys.stderr)
                row = None
            if row is not None:
                rows[name] = row
            elif this_start:
                left_out.append(name)
        codegen = _codegen(request, previous, blobs)
    finally:
        if previous is not None:
            previous.close()
    # Only a sealed tree is known to hold a module the image has no code of.
    until_ready = [name for name in request["until_ready"] if sealed or name in rows]
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- bytes of this build's own, never input
    header = marshal.dumps(
        {
            "python": boot_image.python_identity(),
            "made_by": made_by,
            "sealed": sealed,
            "sources": {name: sources[name] for name in rows} if sealed else {},
            "folders": folders.rows,
            "modules": rows,
            "left_out": left_out,
            "until_ready": until_ready,
            "codegen": codegen,
        }
    )
    total = len(boot_image.MAGIC) + 16 + len(header) + blobs.size
    prefix = boot_image.MAGIC + len(header).to_bytes(8, "little") + total.to_bytes(8, "little")
    return b"".join((prefix, header, *blobs.parts))


def main(argv: list[str]) -> int:
    from kiro_crew.embeddings_child import _watch_parent, _watched_parent

    sealed = argv[:1] == ["--sealed"]
    if sealed:
        argv = argv[1:]
    threading.Thread(target=_watch_parent, args=_watched_parent(argv), daemon=True).start()
    # nosemgrep: python.lang.security.audit.marshal.marshal-usage -- the request of the process that started this one
    request = marshal.loads(sys.stdin.buffer.read())
    for what in ("python", "package_parent"):
        here = {
            "python": boot_image.python_identity(),
            "package_parent": boot_image._PACKAGE_PARENT,
        }[what]
        if request[what] != here:
            print(f"boot image: the request came from another {what}", file=sys.stderr)
            return 2
    if hasattr(os, "nice"):
        os.nice(10)
    data = build(request, sealed=sealed)
    with create_exclusive(Path(argv[0])) as out:
        out.write(data)
    print(f"{len(data) / 1e6:.0f} MB", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
