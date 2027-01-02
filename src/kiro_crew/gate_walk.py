"""One read loop over many files asks once for what every file of it shares.

A loop that reads a folder of agent specs, a tree of skills or every app's records on a
worker thread judges each path on its own, and for each one the inline sensitive-path gate
resolves the anchor roots (``$HOME`` and the home overrides) again. On Windows each
resolution opens the folder several times. Inside :func:`one_walk` the first answer
serves the rest of the loop, while the folders it was made from are still the same ones.

**Every path is still screened, resolved and matched on its own**: only the roots it is
matched against are shared. An answer is kept under the values it is made from and under
the identity of each folder those lead to, which is looked at again on every use. So an
override or a home that changes, or a link repointed anywhere above one, is resolved
again at once. An answer from a dangling link or a folder that cannot be looked at is
never kept, nor one from a spelling that the working directory or the current drive
completes. One change goes unseen until the loop ends: a root folder that is renamed and
then linked to from its old place is still the same folder there. The link screen, which
keeps a path from being opened at all, keeps nothing here.

**A walk is one synchronous loop off the event loop that only reads.** It never opens
around a pass that also writes. Nothing is kept past the block, also not by a context
copied inside it, and on the event loop, where an ``await`` could let anything change
meanwhile, the block keeps nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Callable, Hashable, Iterable, Iterator, Mapping
from contextvars import ContextVar
from typing import TypeVar

_T = TypeVar("_T")


class _Walk:
    """One walk's answers, and whether it still runs. A context copied inside the block
    keeps this object, and ``live`` going false makes it answer like no walk at all."""

    __slots__ = ("answers", "live", "never_kept")

    def __init__(self) -> None:
        #: Each answer with the identities of the folders it was made from.
        self.answers: dict[Hashable, tuple[tuple[Hashable, ...], object]] = {}
        #: The keys whose folders could not all be told apart.
        self.never_kept: set[Hashable] = set()
        self.live = True


#: The walk in progress; ``None`` outside one. A context variable: a thread the walk
#: hands its context to shares it, and every other thread asks for itself.
_WALK: ContextVar[_Walk | None] = ContextVar("gate_walk", default=None)


def _running() -> _Walk | None:
    walk = _WALK.get()
    return walk if walk is not None and walk.live else None


@contextlib.contextmanager
def one_walk() -> Iterator[None]:
    """Keep the answers all paths of this loop share until the block ends."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        yield
        return
    if _running() is not None:  # a walk inside a walk is part of it
        yield
        return
    walk = _Walk()
    token = _WALK.set(walk)
    try:
        yield
    finally:
        walk.live = False
        walk.answers.clear()
        walk.never_kept.clear()
        _WALK.reset(token)


def _names_one_folder(spelling: str) -> bool:
    """Whether *spelling* means the same folder whatever the working directory is."""
    if not os.path.isabs(spelling):
        return False
    return os.name != "nt" or bool(os.path.splitdrive(spelling)[0])


def _identity(folder: str) -> Hashable | None:
    """What *folder* leads to now, every link followed: the folder there, or for one that
    is absent its name and what the folder above it leads to. ``None`` when there is
    nothing to compare: a dangling link, a folder that cannot be looked at."""
    try:
        info = os.stat(folder)
        return (info.st_dev, info.st_ino) if info.st_ino else None
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        return None
    try:
        os.lstat(folder)
        return None
    except FileNotFoundError:
        pass
    except OSError:
        return None
    parent, name = os.path.split(folder)
    above = _identity(parent) if parent != folder else None
    return None if above is None else (name, above)


def _identities(folders: Iterable[str]) -> tuple[Hashable, ...] | None:
    """The :func:`_identity` of each of *folders*; ``None`` when one of them has none, or
    is a spelling that names no one folder."""
    found = []
    for folder in folders:
        identity = _identity(folder) if _names_one_folder(folder) else None
        if identity is None:
            return None
        found.append(identity)
    return tuple(found)


def walk_answer(key: Hashable, folders: Iterable[str], compute: Callable[[], _T]) -> _T:
    """*compute*'s answer, made once per walk for *key* while each of *folders* leads to
    the folder it led to before; outside a walk made on every call. *key* names everything
    else the answer depends on.

    Once a folder of *key* had no identity the walk asks for none of them again, and every
    call is made: a share that does not answer then costs the loop that one wait.
    """
    walk = _running()
    if walk is None or key in walk.never_kept:
        return compute()
    seen = _identities(folders)
    if seen is None:
        walk.never_kept.add(key)
        return compute()
    held = walk.answers.get(key)
    if held is None or held[0] != seen:
        held = walk.answers[key] = (seen, compute())
    return held[1]  # type: ignore[return-value]


def shared_roots(
    logical_home: str,
    variables: tuple[str, ...],
    resolve: Callable[[str], _T],
    as_written: Callable[[str], Mapping[str, str]] = lambda _home: {},
) -> _T:
    """``resolve(logical_home)`` as a :func:`walk_answer`: the roots are made from
    *logical_home* and from the value of each of the environment *variables*.

    *as_written* names the variables whose root *resolve* takes as it is written and looks
    at no folder for, with that root: nothing here looks at it either.
    """
    if _running() is None:
        return resolve(logical_home)
    held = as_written(logical_home)
    values = tuple(os.environ.get(name) for name in variables)
    named = [
        logical_home,
        *(value for name, value in zip(variables, values) if value and name not in held),
    ]
    key = ("roots", logical_home, values, tuple(sorted(held.items())))
    return walk_answer(key, named, lambda: resolve(logical_home))
