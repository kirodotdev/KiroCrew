"""The check on an operator ``LLAMA_CPP_LIB_PATH``: nothing it resolves through may lie in
the agent-writable tree. Imported only by :func:`embeddings_native._load_llama_class` when
an override is set, so it stays off the helper servers' start-up path."""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import sys
from pathlib import Path

from kiro_crew._llama_lib_path import _LIB_PATH_ENV

# The embedding owners' logger: `kirocrew doctor` reads the refusal from it.
logger = logging.getLogger("kiro_crew.embeddings")

#: readlink errors that mean the place is not a link (or is not there): walk on.
#: Windows reports a non-link (``ERROR_NOT_A_REPARSE_POINT``) as ``EINVAL``.
_NOT_A_LINK = frozenset({errno.EINVAL, errno.ENOENT, errno.ENOTDIR})


# The library file names the vendored loader tries in its directory on each
# platform Crew bundles a runtime for (``_vendor/llama_cpp/_ctypes_extensions.py``,
# ``load_shared_library``). A test drives that function per platform and holds
# each row equal to the names it tries. Elsewhere nothing loads (no bundled
# directory), so no name is checked.
_LOADER_LIB_NAMES = {
    "linux": ("libllama.so",),
    "darwin": ("libllama.so", "libllama.dylib"),
    "win32": ("llama.dll", "libllama.dll"),
}


def _lib_path_roots() -> tuple[Path, ...]:
    """The trees an operator's ``LLAMA_CPP_LIB_PATH`` must not pass through.

    The one source this check reads: the trees Crew already refuses a provider
    CLI in (``github_runner.agent_writable_roots``).
    """
    from kiro_crew.github_runner import agent_writable_roots

    return agent_writable_roots()


def _resolution_places(path: Path) -> list[Path]:
    """Every place resolving *path* visits, in order.

    Each directory on the way, each link's own location and everything its
    target names, down to the final name. Each place is spelled from the real
    directory it sits in, so it compares with resolved roots; ``..`` steps back
    from that real directory, as the kernel does. Raises ``OSError`` on a loop
    and on a link it cannot read.
    """
    from kiro_crew import platform_compat

    if not path.is_absolute():
        path = Path.cwd() / path
    places: list[Path] = []
    cur = Path(path.anchor)
    pending = list(path.parts[1:])
    hops = 0
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        step = cur / part
        places.append(step)
        # One readlink answers "is it a link" and "where to", so no name is
        # screened and then read again.
        try:
            raw = os.readlink(step)
        except OSError as exc:
            if exc.errno not in _NOT_A_LINK:
                raise
            cur = step
            continue
        except ValueError:
            # Windows: a reparse point that is neither a symlink nor a junction
            # (ntpath reads it as not a link). A NUL raises it on every platform.
            if sys.platform != "win32" or "\0" in str(step):
                raise
            cur = step
            continue
        hops += 1
        if hops > 40:
            raise OSError(errno.ELOOP, "too many levels of symbolic links", str(step))
        target = Path(platform_compat.strip_extended_length_prefix(raw))
        if target.is_absolute():
            cur = Path(target.anchor)
            pending[:0] = target.parts[1:]
        else:
            pending[:0] = target.parts
    return places


def _root_holding(place: Path, roots: tuple[Path, ...], root_ids: dict) -> Path | None:
    """The root *place* lies in, by spelling or by identity, or None.

    Identity (device and inode of the place or a directory above it) catches a
    case- or normalisation-variant spelling of a root and a second mount of it.
    """
    for root in roots:
        if place == root or root in place.parents:
            return root
    for directory in (place, *place.parents):
        try:
            st = os.stat(directory)
        except OSError:
            continue
        if (st.st_dev, st.st_ino) in root_ids:
            return root_ids[(st.st_dev, st.st_ino)]
    return None


def _tree_place(
    places: list[Path], roots: tuple[Path, ...], root_ids: dict
) -> tuple[Path, Path] | None:
    """The place to name among *places* that lie in a root, with its root, or None.

    The first one below a root (a link or directory the agent can change), else a
    root itself that resolution passed through.
    """
    hits = [(p, r) for p in places if (r := _root_holding(p, roots, root_ids)) is not None]
    below = [(p, r) for p, r in hits if p != r]
    chosen = below or hits
    return chosen[0] if chosen else None


def checked_override_dir(override: str) -> Path | None:
    """The resolved directory to load *override* from, or None after a WARNING."""
    # The same agent-tree rule the default provider policy applies (not its
    # per-component ownership/write checks or strict mode): a library the
    # agent planted there would run its initialisers in this unsandboxed process.
    # Every place resolving the value visits, and every place resolving each
    # library file name the vendored loader tries there, must lie outside every
    # root: a link or a directory inside one can be repointed or renamed between
    # this check and the load. Then nothing the loader's second walk passes
    # through is the agent's to change. Fail closed when it cannot be checked.
    # shortcut: not checked are dependencies the library pulls in (a
    # DT_RUNPATH/RPATH into the tree, or a same-folder dependency symlinked
    # into it) and a hard link to an in-tree file, which needs write access to
    # the outside folder; upgrade to a dependency walk / inode check if reported.
    from kiro_crew import platform_compat

    try:
        roots = _lib_path_roots()
        root_ids = {}
        for root in roots:
            with contextlib.suppress(OSError):
                st = os.stat(root)
                root_ids[(st.st_dev, st.st_ino)] = root
        folded = platform_compat.strip_extended_length_prefix(Path(override).resolve())
        kind = "file" if folded.is_file() else "directory"
        final_root = _root_holding(folded, roots, root_ids)
        file_hit = None
        place_hit = None
        hit2 = _tree_place(_resolution_places(Path(override)), roots, root_ids)
        if hit2 is not None:
            place_hit = (*hit2, folded)
        for name in _LOADER_LIB_NAMES.get(sys.platform, ()):
            lib = folded / name
            real = platform_compat.strip_extended_length_prefix(lib.resolve())
            hit = _root_holding(real, roots, root_ids)
            if hit is not None and file_hit is None:
                file_hit = (real, hit)
            hit2 = _tree_place(_resolution_places(lib), roots, root_ids)
            if hit2 is not None and place_hit is None:
                place_hit = (*hit2, real.parent)
    except Exception:
        logger.warning(
            "Refusing %s=%s: cannot check it against the agent-writable tree; "
            "memory falls back to keyword search",
            _LIB_PATH_ENV,
            override,
            exc_info=True,
        )
        return None
    if final_root is not None:
        logger.warning(
            "Refusing %s=%s: %s is inside the agent-writable tree %s. "
            "Move the llama.cpp build outside it; memory falls back to keyword search.",
            _LIB_PATH_ENV,
            override,
            kind,
            final_root,
        )
        return None
    if file_hit is not None:
        logger.warning(
            "Refusing %s=%s: library file %s is inside the agent-writable tree %s. "
            "Move the llama.cpp build outside it; memory falls back to keyword search.",
            _LIB_PATH_ENV,
            override,
            file_hit[0],
            file_hit[1],
        )
        return None
    if place_hit is not None:
        logger.warning(
            "Refusing %s=%s: resolving it passes through %s, inside the agent-writable "
            "tree %s, which can change before the library loads. Set %s to the resolved "
            "path %s; memory falls back to keyword search.",
            _LIB_PATH_ENV,
            override,
            place_hit[0],
            place_hit[1],
            _LIB_PATH_ENV,
            place_hit[2],
        )
        return None
    return folded
