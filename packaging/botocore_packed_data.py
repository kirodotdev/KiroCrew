"""Read botocore's service descriptions from one archive.

Added to botocore by the Kiro Crew Windows build (``packaging/pack_botocore_data.py``) as
``botocore._packed_data``: the ``data`` folder is two thousand files, most of them never
read, and an install or an update waits for each. ``botocore.loaders`` looks at that folder
with a few functions of ``os`` and opens files in it; it is given :func:`files_or_archive`'s
instead, which answer for a file or folder on the disk first and then for the archive.

Each look asks which archive lies there now. A managed install keeps one folder per version
and may lead the name this process knows its folder by to a newer one while the process still
runs: its archive has other files at other places, and it can have the folder instead.
"""

import functools
import io
import os

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
ARCHIVE = ROOT + ".zip"


def _stamp(status):
    """What tells an archive from another one at its place, also of the same size."""
    return status.st_size, status.st_mtime_ns


@functools.lru_cache(maxsize=1)
def _read(stamp):
    """:func:`_contents` of the archive of this *stamp*; of none, where that is ``None``."""
    if stamp is None:
        return {}, {}, None
    import zipfile

    folders, files = {"": set()}, {}
    with zipfile.ZipFile(ARCHIVE) as archive:
        stamp = _stamp(os.fstat(archive.fp.fileno()))
        for entry in archive.infolist():
            files[entry.filename] = entry.header_offset, entry.file_size
            path = entry.filename
            while path:
                folder, _, leaf = path.rpartition("/")
                folders.setdefault(folder, set()).add(leaf)
                path = folder
    return folders, files, stamp


def _contents():
    """``(folders, files, stamp)`` of the archive that lies there now: each folder's names,
    where in the archive each file lies, and which archive that is."""
    try:
        there = _stamp(os.stat(ARCHIVE))
    except OSError:
        if not os.path.isdir(ROOT):
            raise
        there = None  # a version whose folder was not packed
    return _read(there)


def _name(path):
    """*path* as the archive names it, or ``None`` when it is not below the folder."""
    path = os.path.abspath(path)
    if path == ROOT:
        return ""
    if path.startswith(ROOT + os.sep):
        return path[len(ROOT) + 1 :].replace(os.sep, "/")
    return None


def isdir(path):
    return os.path.isdir(path) or _name(path) in _contents()[0]


def isfile(path):
    return os.path.isfile(path) or _name(path) in _contents()[1]


def exists(path):
    return os.path.exists(path) or isdir(path) or isfile(path)


def listdir(path):
    packed = _contents()[0].get(_name(path))
    if packed is None:
        return os.listdir(path)
    return sorted(packed.union(os.listdir(path) if os.path.isdir(path) else ()))


def _open(path):
    """The stored bytes of *path* as a file, or *path* itself when it is one."""
    for _ in range(2):  # the archive can be replaced between the look and the read
        if os.path.isfile(path):
            return path
        _, files, stamp = _contents()
        at = files.get(_name(path))
        if at is None:
            return path
        with open(ARCHIVE, "rb") as stream:
            if _stamp(os.fstat(stream.fileno())) != stamp:
                continue
            # A zip entry: 30 bytes, of which the last four say how long the name and the
            # extra field after them are, then the data, which is stored as it is.
            stream.seek(at[0])
            head = stream.read(30)
            skip = int.from_bytes(head[26:28], "little") + int.from_bytes(head[28:], "little")
            stream.seek(skip, 1)
            return io.BytesIO(stream.read(at[1]))
    raise OSError(f"{ARCHIVE} is not the archive that was there a moment ago")


class _Path:
    isdir, isfile, exists = staticmethod(isdir), staticmethod(isfile), staticmethod(exists)

    def __getattr__(self, name):
        return getattr(os.path, name)


class _Os:
    path, listdir = _Path(), staticmethod(listdir)

    def __getattr__(self, name):
        return getattr(os, name)


def files_or_archive(open_methods):
    """An ``os`` and *open_methods* (``botocore.loaders._JSON_OPEN_METHODS``) that also know
    the archive."""

    def opener(method):
        def open_(path, mode="r", *args, **kwargs):
            found = _open(path)
            if found is path or method is not open:  # gzip.open takes a file as well
                return method(found, mode, *args, **kwargs)
            return found if "b" in mode else io.TextIOWrapper(found, *args, **kwargs)

        return open_

    return _Os(), {suffix: opener(method) for suffix, method in open_methods.items()}
