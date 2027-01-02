"""One skills-list build's view of the disk: each path read once, each reading noted.

``collect_skills_blocking`` asks the same few folders thousands of questions: every row's
``SKILL.md`` is stat'ed, resolved and matched, and every agent's ``skill://`` mapping is
resolved, all below the same homes. :func:`one_listing_view` opens one view for the build,
and the readers here answer from it:

* :func:`listing_resolve` is ``Path.resolve`` and :func:`listing_realpath` is
  ``os.path.realpath``, with each folder ``lstat``'ed once;
* :func:`listing_stat` is ``os.stat``, once per path, and :func:`listing_is_dir`,
  :func:`listing_is_file` and :func:`listing_lexists` ask through it or beside it;
* :func:`listing_verdict` is the sensitive-path gate's answer about a resolved path;
* :func:`listing_value` is any other question, asked again whole at each check.

Each reading is also noted in the view's :class:`~kiro_crew.dashboard.read_facts.ReadFacts`
before the build uses it, which is what lets the next request ask whether the built rows
still stand (:mod:`kiro_crew.dashboard.prepared_view`). A folder that is listed is noted
through :func:`listing_facts`.

Nothing a view holds outlives its build. Outside a view each reader is the plain call.

Served through :mod:`kiro_crew.dashboard.handlers._shared`, which callers and tests
import and patch; this module never imports it."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from typing import Callable, Mapping, TypeVar

from kiro_crew.dashboard.read_facts import ReadFacts
from kiro_crew.security.gate_state import canonical_gate_state, gate_state_decides

#: The open build's view, None outside one. A context variable, so a pool thread started
#: without the build's context resolves every path whole.
_LISTING_VIEW: ContextVar[_ResolveView | None] = ContextVar("listing_resolve_view", default=None)

#: What a resolution answered: the path as text, or the error's type and number.
_Outcome = str | tuple[str, int]

_T = TypeVar("_T")


def _resolve_whole(path: Path, strict: bool) -> Path:
    """``path.resolve()``, called as the listing called it before the view existed."""
    return path.resolve(strict=True) if strict else path.resolve()


def _failure(exc: Exception) -> _Outcome:
    return (type(exc).__name__, getattr(exc, "errno", None) or 0)


def _resolve_outcome(path: Path, strict: bool) -> _Outcome:
    try:
        return os.fspath(_resolve_whole(path, strict))
    except (OSError, RuntimeError, ValueError) as exc:
        return _failure(exc)


def _is_plain(text: str) -> bool:
    """Whether a path's canonical form is its parent's plus its last name, or that link's target.

    POSIX, absolute, and no empty, ``.`` or ``..`` name. On Windows a canonical path is also
    respelled (letter case, short names, drives), so it is never put together by name.
    """
    return (
        os.sep == "/"
        and text.startswith("/")
        and not text.startswith("//")
        and all(name not in ("", ".", "..") for name in text[1:].split(os.sep))
    )


class _NotFollowed(OSError):
    """A link this view does not follow by name; the standard library answers for it."""


class _ResolveView:
    """``Path.resolve`` and ``os.stat`` for ONE catalog build, each question asked once.

    ``Path.resolve`` walks a path from the root, one ``lstat`` per folder, and the catalog
    build resolves several hundred paths that share a few dozen folders. Where ``$HOME``
    sits under a link every one of them reads the whole chain again, and in a busy gateway
    each read waits for the GIL. Here a path is its parent's answer joined with its own
    name, so a build reads each folder once, and a link is followed the same way.

    The answer is ``Path.resolve``'s: a parent's canonical form plus a name that is no link
    IS the canonical path, and a link's target is the same rule applied to its text. What
    that rule does not cover goes to ``Path.resolve`` whole, so loops and errors come from
    the standard library: a leaf that cannot be read, a path or a link text with an inner
    ``..``, a relative path. Answers live for one build, and only for a name that could be
    read and, for a link, a target that exists: a name missing now may be created before
    the build ends, and a path under it must then be resolved through it.

    Each ``lstat`` is noted as a step of the facts, so an answer put together here needs no
    note of its own. An answer taken whole is noted whole.

    *resolved* holds strict answers of an earlier build, by path, for a build whose facts
    include that one's: its notes end with any change that would change them.
    """

    def __init__(
        self, facts: ReadFacts | None = None, resolved: Mapping[str, str] | None = None
    ) -> None:
        self.facts = ReadFacts() if facts is None else facts
        self._earlier = resolved or {}
        self._answers: dict[tuple[str, bool], Path] = {}
        self._stats: dict[str, os.stat_result] = {}
        self._whole: dict[tuple[str, str], _Outcome] = {}
        self._following: set[str] = set()
        self._gate_noted = False

    def stat(self, path: str) -> os.stat_result:
        """``os.stat(path)``. An error is not kept: the file may appear before the build ends."""
        known = self._stats.get(path)
        if known is None:
            known = self._stats[path] = self.facts.stat(path)
        return known

    def is_there(self, path: str) -> bool:
        """``os.path.lexists(path)``."""
        try:
            st = os.lstat(path)
        except (OSError, ValueError) as exc:
            self.facts.component(os.path.dirname(path), path, exc)
            return False
        self.facts.component(os.path.dirname(path), path, st)
        return True

    def verdict(self, resolved: str, ask: Callable[[], _T]) -> _T:
        """What *ask* answers about the canonical path *resolved*.

        Every verdict is made from the same few sets, so those are noted once, before the
        first one is used. A spelling they do not decide alone is asked again itself.
        """
        if not self._gate_noted:
            self._gate_noted = True
            try:
                self.facts.value(canonical_gate_state, canonical_gate_state())
            except Exception:  # noqa: BLE001 - the gate decides; only keeping needs the note
                self.facts.unprovable()
        answer = ask()
        if not gate_state_decides(resolved):
            self.facts.value(ask, answer)
        return answer

    def resolve(self, path: Path, *, strict: bool = False) -> Path:
        text = os.fspath(path)
        known = self._answers.get((text, strict))
        if known is not None:
            return known
        if text in self._earlier:
            return type(path)(self._earlier[text])
        answer, keep = self._resolve_uncached(path, text, strict)
        if keep:
            self._answers[(text, strict)] = answer
        return answer

    def realpath(self, text: str) -> str:
        if _is_plain(text):
            try:
                return os.fspath(self.resolve(Path(text)))
            except (OSError, RuntimeError):
                pass  # a loop, which realpath spells where resolve raises
        answer = os.path.realpath(text)
        self._noted_whole("realpath", text, partial(os.path.realpath, text), answer)
        return answer

    def _noted_whole(
        self, kind: str, text: str, ask: Callable[[], _Outcome], answer: _Outcome
    ) -> None:
        """Note an answer the steps do not explain, so a check asks for it again."""
        seen = self._whole.get((kind, text))
        if seen is None:
            self._whole[(kind, text)] = answer
            self.facts.value(ask, answer)
        elif seen != answer:
            self.facts.unprovable()

    def _ask_whole(self, path: Path, strict: bool) -> Path:
        ask = partial(_resolve_outcome, path, strict)
        kind, text = ("strict" if strict else "lax"), os.fspath(path)
        try:
            answer = _resolve_whole(path, strict)
        except (OSError, RuntimeError, ValueError) as exc:
            self._noted_whole(kind, text, ask, _failure(exc))
            raise
        self._noted_whole(kind, text, ask, os.fspath(answer))
        return answer

    def _resolve_uncached(self, path: Path, text: str, strict: bool) -> tuple[Path, bool]:
        """The answer for *path*, and whether the build may reuse it."""
        if not _is_plain(text):
            return self._ask_whole(path, strict), False
        parent, leaf = os.path.split(text)
        try:
            base = parent if parent == "/" else os.fspath(self.resolve(Path(parent)))
        except (OSError, RuntimeError):
            return self._ask_whole(path, strict), False
        candidate = os.path.join(base, leaf)
        try:
            st = os.lstat(candidate)
        except (OSError, ValueError) as exc:
            self.facts.component(base, candidate, exc)
            return _resolve_whole(path, strict), False
        self.facts.component(base, candidate, st)
        if not stat.S_ISLNK(st.st_mode):
            answer = type(path)(candidate)
            if candidate != text:
                # A canonical path resolves to itself; its steps were all read above.
                self._answers.setdefault((candidate, False), answer)
                self._answers.setdefault((candidate, True), answer)
            return answer, True
        link = type(path)(candidate)
        try:
            return type(path)(self._follow(candidate, base)), True
        except (OSError, RuntimeError, ValueError):
            pass
        if strict:
            return self._ask_whole(link, True), True
        # A link whose target is missing may gain one before the build ends.
        return self._ask_whole(link, False), False

    def _follow(self, link: str, base: str) -> str:
        """The canonical target of *link*, a name in the canonical folder *base*. It must exist.

        ``base`` holds no link, so a leading ``..`` is its parent folder. After a name, ``..``
        would leave whatever that name leads to, which the standard library decides. So does
        a target that runs into a link this call is already following.
        """
        if link in self._following:
            raise _NotFollowed(link)
        self._following.add(link)
        try:
            target = os.readlink(link)
            here = "/" if target.startswith("/") else base
            named = False
            for name in target.split(os.sep):
                if name in ("", "."):
                    continue
                if name == "..":
                    if named:
                        raise _NotFollowed(link)
                    here = os.path.dirname(here)
                    continue
                named = True
                here = os.fspath(self.resolve(Path(os.path.join(here, name)), strict=True))
            if target.endswith("/") and not stat.S_ISDIR(os.lstat(here).st_mode):
                raise _NotFollowed(link)
            return here
        finally:
            self._following.discard(link)


@contextmanager
def one_listing_view(
    facts: ReadFacts | None = None, *, resolved: Mapping[str, str] | None = None
) -> Iterator[None]:
    """Let the readers here share one view until the block ends, noting in *facts*.

    Inside an open view this joins it, so *facts* belongs to the outermost caller. With
    *resolved*, strict answers of the build whose facts *facts* includes, those are used.
    """
    if _LISTING_VIEW.get() is not None:
        yield
        return
    token = _LISTING_VIEW.set(_ResolveView(facts, resolved))
    try:
        yield
    finally:
        _LISTING_VIEW.reset(token)


def listing_facts() -> ReadFacts:
    """Where the open view notes what the build reads. Outside one: notes nobody asks."""
    view = _LISTING_VIEW.get()
    return ReadFacts() if view is None else view.facts


def listing_stat(path: str) -> os.stat_result:
    """``os.stat(path)``, through the open listing view when there is one."""
    view = _LISTING_VIEW.get()
    return os.stat(path) if view is None else view.stat(path)


def listing_resolve(path: Path, *, strict: bool = False) -> Path:
    """``path.resolve(strict=strict)``, through the open listing view when there is one."""
    view = _LISTING_VIEW.get()
    if view is None:
        return _resolve_whole(path, strict)
    return view.resolve(path, strict=strict)


def listing_realpath(path: str) -> str:
    """``os.path.realpath(path)``, through the open listing view when there is one."""
    view = _LISTING_VIEW.get()
    return os.path.realpath(path) if view is None else view.realpath(path)


def _is_kind(path: Path, kind: Callable[[int], bool], plain: Callable[[Path], bool]) -> bool:
    view = _LISTING_VIEW.get()
    if view is None:
        return plain(path)
    try:
        return kind(view.stat(os.fspath(path)).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        # Which other errors read as "no" and which are raised differs between versions.
        return plain(path)


def listing_is_dir(path: Path) -> bool:
    """``path.is_dir()``, through the open listing view when there is one."""
    return _is_kind(path, stat.S_ISDIR, Path.is_dir)


def listing_is_file(path: Path) -> bool:
    """``path.is_file()``, through the open listing view when there is one."""
    return _is_kind(path, stat.S_ISREG, Path.is_file)


def listing_lexists(path: str) -> bool:
    """``os.path.lexists(path)``, noted in the open listing view when there is one."""
    view = _LISTING_VIEW.get()
    return os.path.lexists(path) if view is None else view.is_there(path)


def listing_verdict(resolved: str, ask: Callable[[], _T]) -> _T:
    """``ask()``, the sensitive-path gate's answer about *resolved*, a canonical path.

    *ask* decides at every build. What is noted only tells the next request whether it
    would decide the same.
    """
    view = _LISTING_VIEW.get()
    return ask() if view is None else view.verdict(resolved, ask)


def listing_value(ask: Callable[[], _T]) -> _T:
    """``ask()``, noted whole: a check asks it again and compares. The caller must not
    change the answer in place."""
    view = _LISTING_VIEW.get()
    answer = ask()
    if view is not None:
        view.facts.value(ask, answer)
    return answer
