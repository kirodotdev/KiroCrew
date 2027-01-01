"""One session start's reuse of a read every sub-agent target repeats.

A KAS session start projects its own agent and then each sub-agent target its
``availableAgents`` names (``acp.kas_subagent_targets``). Each target asks the same
questions of the same files: which installed app declares an agent, and what each
skill file in scope holds. Inside :func:`one_build` the first answer is kept and
handed to every later asker of the same key, so a start with eight targets reads
each file once instead of eight times. A KAS process spawn opens a block of its
own around its handshake's spec read (``acp.runtime_spawn_launch``), which asks
twice which installed app owns the agent. A Bot turn's essentials build opens one
too (``context_assembly.member_gates._build_v2_essentials``), the one block that
opts in to :data:`AGENT_SPEC` and :data:`MEMBER_SOUL`: there an unfenced agent
spec read (``agent_discovery._read_agent_spec``) and a Bot's Soul record
(``members.read_member_soul``) are read once while each entry's identity stays
equal. A replaced file, or one whose size, link count or timestamps move, is read
again. Every other block reads them each time.

Nothing outlives the ``with`` block: the next session start reads everything again,
so a file changed between two starts is always read fresh. Outside a block
:func:`reuse` computes every time, exactly as before. A computation that raises
stores nothing, so the next asker tries again, as it did before. The scope is a
``ContextVar``, so a thread or task that did not enter the block sees none.

What one block keeps is bounded: at most :data:`MAX_KEPT` answers whose weights
(each caller's measure of what its answer and key hold, in characters) add up to at
most :data:`MAX_KEPT_WEIGHT`. An answer past either bound is computed and handed
back without being kept, so a large tree costs the old repeated reads, never memory.

An agent-spec rebuild derives a dozen specs from the same grants, launchers and
config, so it opens its own block with :func:`one_rebuild`. That block keeps only
the questions its caller names and drops them all when an input they depend on
moves, so a rebuild never writes a later spec from an answer the operator or the
fleet has since changed.

The one block whose answers outlive its ``with`` is a loop's: a loop that asks the
same files the same questions on every pass keeps its answers from one pass to the
next in a :class:`~kiro_crew.build_reuse_standing.Standing`.
"""

from __future__ import annotations

import functools
import os
import stat
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

if TYPE_CHECKING:
    from kiro_crew.build_reuse_standing import Standing
    from kiro_crew.config.loader import KiroCrewConfig

_T = TypeVar("_T")


class FileIdentity(NamedTuple):
    """Metadata that distinguishes one filesystem entry version from another."""

    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int
    link_count: int
    mode: int


#: The most answers one block keeps.
MAX_KEPT = 8192
#: The most weight, in characters, one block keeps.
MAX_KEPT_WEIGHT = 8 * 1024 * 1024
#: The question :func:`rebuild_config` keeps, for the block that names it.
REBUILD_CONFIG = "agent.crew_config"
#: What a pass over the installed apps keeps (``apps.app_file_reads``): an app's
#: decoded ``installed.json`` and its parsed ``app.json``.
APP_RECORD = "apps.record"
APP_MANIFEST = "apps.manifest"
#: An app's stored approved set, its text and its decoded JSON
#: (``apps.app_file_reads.grants_json``): kept only by a block that names it.
APP_GRANTS = "apps.grants"
#: Which app owns each MCP server name (``agent_materialization.mcp_sources``).
APP_MCP_OWNERS = "apps.mcp_owners"
#: The names in the agents folder (``apps.bridges_sources``), and the server names in the
#: Kiro MCP file every kiro-cli agent shares (``apps.bridges_mcp``).
AGENTS_LISTING = "apps.agents_listing"
SHARED_MCP_NAMES = "apps.shared_mcp_names"
#: Where the built-in apps this Kiro Crew ships lie, links followed (``apps.execution``).
BUILTIN_SOURCES = "apps.builtin_sources"
#: The bytes of an unfenced agent spec read (``agent_discovery._read_agent_spec``) and
#: of a Bot's Soul record (``members.read_member_soul``): kept only by a block that
#: opts in to them, such as through ``one_build(opt_in=True)``.
AGENT_SPEC = "agent_spec"
MEMBER_SOUL = "member.soul_record"
_OPT_IN_ONLY = frozenset({AGENT_SPEC, MEMBER_SOUL})
#: Questions no block keeps unless it names them in its *questions*.
_NAMED_ONLY = frozenset({APP_GRANTS})
#: What one kept config weighs against :data:`MAX_KEPT_WEIGHT`.
_CONFIG_WEIGHT = 256 * 1024


@dataclass
class _Kept:
    answers: dict[Hashable, Any] = field(default_factory=dict)
    weight: int = 0
    #: The first items of the keys this block keeps; ``None`` keeps every key.
    questions: frozenset[str] | None = None
    #: Whether this block keeps every question in :data:`_OPT_IN_ONLY`.
    opt_in: bool = False
    #: What the kept answers depend on, as :func:`one_rebuild` was given it, and its
    #: value when the block began or last dropped its answers.
    inputs: Callable[[], object] | None = None
    seen: object = None
    #: The loop whose answers this block reads and keeps (``Standing.asking``).
    standing: Standing | None = None


#: The answers kept for the block in progress, or ``None`` outside one.
_KEPT: ContextVar[_Kept | None] = ContextVar("build_reuse_kept", default=None)


@contextmanager
def one_build(*, opt_in: bool = False) -> Iterator[None]:
    """Keep the answers :func:`reuse` computes until the block ends.

    *opt_in* keeps every question in :data:`_OPT_IN_ONLY`. A nested block keeps using
    the outer block's answers, and keeps only what that block keeps.
    """
    if _KEPT.get() is not None:
        yield
        return
    token = _KEPT.set(_Kept(opt_in=opt_in))
    try:
        yield
    finally:
        _KEPT.reset(token)


@contextmanager
def one_rebuild(inputs: Callable[[], object], questions: frozenset[str]) -> Iterator[None]:
    """A block of its own that keeps *questions* only while *inputs* stays equal.

    *questions* names the first item of each key to keep; every other question is
    computed each time, as outside a block. *inputs* returns a value that differs
    once anything those answers depend on has moved. It is read here, before any
    answer is computed, and again at each :func:`drop_if_moved`.

    A new block even inside another one: an answer an outer block kept before the
    rebuild began never reaches it, and the outer block has its own answers again
    when this one ends.
    """
    token = _KEPT.set(_Kept(questions=questions, inputs=inputs, seen=inputs()))
    try:
        yield
    finally:
        _KEPT.reset(token)


def drop_if_moved() -> None:
    """Forget the answers of the :func:`one_rebuild` in progress if its inputs moved.

    Each spec writer calls this before it asks its first question, so what a moved
    ceiling, profile or config can still reach is at most the one spec being derived
    when it moved. A no-op outside a rebuild's block.
    """
    held = _KEPT.get()
    if held is None or held.inputs is None:
        return
    now = held.inputs()
    if now != held.seen:
        held.answers.clear()
        held.weight = 0
        held.seen = now


def _keeps(held: _Kept, key: Hashable) -> bool:
    """Whether *held* keeps the answer of *key*, whose first item names its question."""
    question = key[0] if isinstance(key, tuple) and key else None
    if held.questions is not None:
        return question in held.questions
    return question not in _NAMED_ONLY and (question not in _OPT_IN_ONLY or held.opt_in)


def reuse(key: Hashable, compute: Callable[[], _T], *, weight: Callable[[_T], int]) -> _T:
    """*compute*'s answer, kept under *key* for the rest of the block (in a loop's
    ``Standing``, until a pass ends without asking it).

    *key* must name every input the answer depends on; the answer must not be
    changed by whoever receives it. *weight* measures, in characters, what keeping
    the answer and *key* holds; an answer that does not fit the block's budget is
    not kept.
    """
    kept = _KEPT.get()
    if kept is None or not _keeps(kept, key):
        return compute()
    if kept.standing is not None:
        return kept.standing.answer(key, compute, weight)
    if key in kept.answers:
        return kept.answers[key]  # type: ignore[no-any-return]
    value = compute()
    cost = max(0, weight(value))
    if len(kept.answers) < MAX_KEPT and kept.weight + cost <= MAX_KEPT_WEIGHT:
        kept.answers[key] = value
        kept.weight += cost
    return value


def keeps(question: str) -> bool:
    """Whether the block in progress keeps the answers of *question*; ``False`` outside one.

    For a reader that looks at its file before it knows its key: outside such a block it
    does not look.
    """
    held = _KEPT.get()
    return held is not None and _keeps(held, (question,))


def file_identity(path: Path | str) -> FileIdentity | None:
    """What tells one written version of *path* from the next, or ``None`` unread.

    Device, inode, size, modification and change times, link count and mode of the
    entry itself, never of a link's target.
    """
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return FileIdentity(
        st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_nlink, st.st_mode
    )


def reuse_file(
    question: str, path: Path | str, read: Callable[[], _T], *, weight: Callable[[_T], int]
) -> _T:
    """*read*'s answer about what is at *path*, kept while the same thing is still there.

    For a pass that asks one file, or one folder's listing, the same question many
    times: every ask looks at *path* again, and only an unchanged identity
    (:func:`file_identity`, taken before the read) gets the kept answer, so a change
    made during the pass is read. A link is never kept: its own identity says nothing
    about its target. Computes every time outside a block, and in a block that does
    not keep *question*. The answer must not be changed by whoever receives it.
    """
    if not keeps(question):
        return read()
    identity = file_identity(path)
    if identity is None or not (stat.S_ISREG(identity[-1]) or stat.S_ISDIR(identity[-1])):
        return read()
    return reuse((question, str(path), identity), read, weight=weight)


def once_while_apps_stand(read: Callable[[], dict[str, bool]]) -> Callable[[], dict[str, bool]]:
    """*read*, which derives one answer from every installed app, asked once per rebuild.

    A rebuild asks who owns the MCP servers when it begins and again under the locks it
    writes under, so that an app turned off or removed in between is seen. Each ask after
    the first looks at every app's files (``apps.app_file_reads.installed_apps_state``)
    and reads them again only when one of them changed. Outside such a block, and when
    that look fails, *read* runs.
    """

    @functools.wraps(read)
    def answer() -> dict[str, bool]:
        held = _KEPT.get()
        if held is None or held.questions is None or APP_MCP_OWNERS not in held.questions:
            return read()
        # Deferred: the apps package reaches back into this module's importers.
        from kiro_crew.apps.app_file_reads import installed_apps_state

        try:
            state = tuple(installed_apps_state().items())
        except Exception:  # noqa: BLE001 -- unknown files keep nothing
            return read()
        owners: dict[str, bool] = reuse((APP_MCP_OWNERS, state), read, weight=len)
        return dict(owners)

    return answer


def kept(key: Hashable) -> Any:
    """The answer the block in progress holds for *key*, or ``None``; computes nothing.

    For a step that can skip its own read when an earlier step of the same block
    learned enough (:func:`reuse` stores the answer) and otherwise does the read
    under its own checks and audit label.
    """
    held = _KEPT.get()
    return None if held is None else held.answers.get(key)


def rebuild_config(load: Callable[[], _T]) -> _T:
    """The crew config *load* returns, loaded once per :func:`one_rebuild` block.

    For a reader that takes a value from it and changes nothing. Checks the block's
    inputs first (:func:`drop_if_moved`): some specs read their model here before they
    ask anything else, and a kept config is the one the files still say. Outside a
    rebuild, a session start's block included, every call loads. A load that raises is
    not kept, so each caller's own fallback runs as it would without the block.
    """
    held = _KEPT.get()
    if held is None or held.questions is None:
        return load()
    drop_if_moved()
    return reuse((REBUILD_CONFIG,), load, weight=lambda _: _CONFIG_WEIGHT)


def settings_in_force() -> KiroCrewConfig:
    """The settings the gateway runs under, read once per :func:`one_rebuild` block.

    ``live.load_last_valid``, not a fresh load: a ``config.json`` torn mid-save loads
    as defaults, which a spec writer would write over a saved pin.
    """
    from kiro_crew.config import live

    return rebuild_config(lambda: live.load_last_valid(live.snapshot()))


def in_one_build(compute: Callable[[], _T]) -> _T:
    """*compute*'s answer, computed inside :func:`one_build`."""
    with one_build():
        return compute()
