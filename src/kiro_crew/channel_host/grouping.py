"""Run the entries that hold one chat app's credentials as one server.

A chat app gives each event to one of an app's connections. Two entries on the
same credentials are two connections, so each misses the events the other got.
The host therefore runs such entries as one server holding every bot of them,
and gives each conversation to one bot (:meth:`settings.ServerSpec.takes`).
``config.json`` is not changed: an entry stays one Bot's own.

Entries are one group when their whole start is the same: chat app, command and
environment, each ``secret://`` reference resolved first. Entries that share a
credential but not the rest stay apart, with a warning. The values are compared
as keyed digests held in this process's memory; no log line, state file or
server name is made from one.

A group whose bots would take one conversation twice (two list the same one, two
list none, two take what nobody names or two take direct messages, each bot read in
its own shape: ``settings.claim_conflict``) is not started, and the Bots page says why.

A group's server has a name of its own, made from its entries' names, so its
inbox and cursors are never an entry's. An entry that joins or leaves a group
starts from now: :func:`clear_stale` removes the state it would otherwise read.
shortcut: a group whose entries change starts every bot of it from now, since its
name changes; key the name by something that outlives one entry if that costs
messages in practice.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import shutil
from collections.abc import Callable, Collection
from dataclasses import replace
from pathlib import Path
from typing import Any

from kiro_crew.channel_host.settings import (
    _CREDENTIAL_SHAPED,
    ServerSpec,
    claim_conflict,
    valid_name,
)
from kiro_crew.owner_only_files import ensure_directory

logger = logging.getLogger(__name__)

#: Keys every digest of this process. Never saved: a digest means nothing outside it.
_KEY = secrets.token_bytes(32)
#: A server's log in its state folder (``host.ServerProcess._open_log``).
LOG_NAME = "server.log"
#: The folder under the host's state that names each running server whose state
#: is stale: one empty file per server name (:func:`clear_stale`).
MARKS = "stale"
#: A group's server name: ``<chat app>-shared-<digest of its entry names>``.
_GROUP_NAME = re.compile(r"^[A-Za-z0-9._-]+-shared-[0-9a-f]{12}$")

#: ``resolve(env)`` returns *env* with each ``secret://`` reference resolved, or raises.
Resolve = Callable[[dict[str, str]], dict[str, str]]


def _digest(*parts: str) -> bytes:
    h = hashlib.blake2b(key=_KEY, digest_size=16)
    for part in parts:
        h.update(len(part).to_bytes(4, "big") + part.encode("utf-8", "surrogatepass"))
    return h.digest()


#: Chat apps whose entries are never run as one server.
NEVER_GROUPED = frozenset({"wecom"})


def _identity(spec: ServerSpec, resolve: Resolve) -> tuple[bytes, frozenset[bytes]] | None:
    """*spec*'s whole start as one digest, and one digest per credential it holds.

    None for an entry with no credential in its environment (a stand-in server, or
    one that reads its tokens from a file), or one whose reference does not resolve:
    such an entry is never grouped.
    """
    if spec.policy_member in NEVER_GROUPED:
        # One WeCom AI bot per Bot: a second entry on the same bot is refused instead
        # (``app_previews.held_back``), so a group never forms over it.
        return None
    if spec.env.get("SLACK_RUST_SERVER") == "1":
        logger.warning(
            "channel host: server %r runs the Rust Slack server, which has no conversation "
            "filter before its queue; not grouped",
            spec.name,
        )
        return None
    try:
        env = resolve(dict(spec.env))
    except Exception:  # noqa: BLE001 - the entry's own start reports the reference
        return None
    held = frozenset(
        _digest(spec.policy_member, value)
        for key, value in env.items()
        if _CREDENTIAL_SHAPED.search(key) and value
    )
    if not held:
        return None
    whole = _digest(
        spec.policy_member, *spec.command, "", *(p for item in sorted(env.items()) for p in item)
    )
    return whole, held


def group_name(channel_type: str, entries: list[str]) -> str:
    """The server name of the group of *entries*; another set of entries has another."""
    names = hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest()[:12]
    return f"{channel_type}-shared-{names}"


def group_servers(
    specs: list[ServerSpec], resolve: Resolve, *, unformed: set[str] | None = None
) -> tuple[list[ServerSpec], dict[str, dict[str, Any]]]:
    """The servers to run for *specs*, and what the Bots page reads per grouped entry.

    The second value maps an entry's name to ``{"server", "entries", "with",
    "direct", "refused", "other", "conversation"}``: the group's server name, the
    other entries of it, their Bots, the Bot that takes direct messages ("" for
    none), and for a group that is not started the reason (``shared_conversation``
    or ``shared_no_list``) with the other Bot and the conversation it names.
    ``second`` names the second conflicting Bot only for an entry holding neither.
    An entry that runs alone has no row. *unformed* collects groups that cannot be
    represented because their names clash or are invalid. Blocking: *resolve* reads the vault.
    """
    identities = {s.name: _identity(s, resolve) for s in specs}
    groups: dict[bytes, list[ServerSpec]] = {}
    for spec in specs:
        identity = identities[spec.name]
        if identity is not None:
            groups.setdefault(identity[0], []).append(spec)
    taken = {s.name for s in specs}
    #: Per entry name: the server that stands in its place, or None to run nothing.
    placed: dict[str, ServerSpec | None] = {}
    state: dict[str, dict[str, Any]] = {}
    for members in groups.values():
        serving = sorted((m for m in members if m.bots), key=lambda m: m.name)
        if serving:
            for idle in (m for m in members if not m.bots):
                # It serves no bot and would still take a share of the app's events.
                logger.warning(
                    "channel host: server %r serves no bot and holds the credentials of %r; "
                    "not started",
                    idle.name,
                    serving[0].name,
                )
                placed[idle.name] = None
        if len(serving) < 2:
            continue
        entries = [m.name for m in serving]
        name = group_name(serving[0].policy_member, entries)
        bots = tuple(b for m in serving for b in m.bots)
        conflict = claim_conflict(bots)
        if conflict is None and (
            len({b.name for b in bots}) != len(bots) or name in taken or not valid_name(name)
        ):
            logger.warning(
                "channel host: servers %s hold the same credentials but cannot run as one "
                "(two bots share a name); each runs alone and may miss the other's events",
                ", ".join(entries),
            )
            if unformed is not None:
                unformed.add(name)
            continue
        merged = replace(serving[0], name=name, bots=bots, shared=True)
        direct = merged.direct_message_bot()
        for member in serving:
            state[member.name] = {
                "server": member.name if name in taken or not valid_name(name) else name,
                "entries": [e for e in entries if e != member.name],
                "with": [b.crew_bot or b.name for m in serving if m is not member for b in m.bots],
                "direct": (direct.crew_bot or direct.name) if direct is not None else "",
                "refused": "",
                "other": "",
                "conversation": "",
            }
            placed[member.name] = None
        if conflict is None:
            placed[serving[0].name] = merged
            logger.info(
                "channel host: servers %s hold the same credentials; run as one server %r",
                ", ".join(entries),
                name,
            )
            if direct is None:
                logger.info(
                    "channel host: no bot of %r takes direct messages: each lists conversations",
                    name,
                )
            continue
        labels = {id(b): b.crew_bot or f"{m.name}/{b.name}" for m in serving for b in m.bots}
        logger.warning(
            "channel host: servers %s hold the same credentials but %r and %r would both "
            "take %s; not started",
            ", ".join(entries),
            labels[id(conflict.first)],
            labels[id(conflict.second)],
            conflict.conversation
            or (
                "direct messages"
                if conflict.code == "shared_direct_messages"
                else "every conversation no bot lists"
            ),
        )
        for member in serving:
            mine = {id(b) for b in member.bots}
            pair = (conflict.first, conflict.second)
            # Named from each entry's side: the other bot of the pair, or the pair's
            # first for an entry that holds neither.
            other = next((b for b in pair if id(b) not in mine), conflict.first)
            if not any(id(b) in mine for b in pair):
                state[member.name]["second"] = labels[id(conflict.second)]
            state[member.name].update(
                refused=conflict.code,
                other=labels[id(other)],
                conversation=conflict.conversation,
            )
    for spec in specs:
        # One entry of several bots under listening rules routes as a shared server
        # does (``ServerSpec.routes``), so a clash of its own bots is refused the same way.
        conflict = (
            claim_conflict(spec.bots)
            if spec.name not in placed and spec.name not in state and spec.routes
            else None
        )
        if conflict is None:
            continue
        first = conflict.first.crew_bot or f"{spec.name}/{conflict.first.name}"
        second = conflict.second.crew_bot or f"{spec.name}/{conflict.second.name}"
        logger.warning(
            "channel host: server %r: %r and %r would both take %s; not started",
            spec.name,
            first,
            second,
            conflict.conversation
            or (
                "direct messages"
                if conflict.code == "shared_direct_messages"
                else "every conversation no bot names"
            ),
        )
        placed[spec.name] = None
        state[spec.name] = {
            "server": spec.name,
            "entries": [],
            "with": [],
            "direct": "",
            "refused": conflict.code,
            "other": first,
            "second": second,
            # Each of the pair reads the other as the Bot it clashes with.
            "others": {first: second, second: first},
            "conversation": conflict.conversation,
        }
    _warn_part_shared(specs, identities)
    run: list[ServerSpec] = []
    for spec in specs:
        stand_in = placed.get(spec.name, spec)
        if stand_in is not None:
            run.append(stand_in)
    return run, state


def _warn_part_shared(
    specs: list[ServerSpec], identities: dict[str, tuple[bytes, frozenset[bytes]] | None]
) -> None:
    """Warn once per pair of entries that share a credential but not their whole start."""
    known = [(s.name, i) for s in specs if (i := identities[s.name]) is not None]
    for at, (name, identity) in enumerate(known):
        for other, theirs in known[at + 1 :]:
            if identity[0] != theirs[0] and identity[1] & theirs[1]:
                logger.warning(
                    "channel host: servers %r and %r share a credential but not their whole "
                    "setup; each runs alone and may miss the other's events",
                    name,
                    other,
                )


def restart_names(names: Collection[str], shared: dict[str, dict[str, Any]]) -> frozenset[str]:
    """Include each named entry's server and peers under the grouping being applied."""
    named = set(names)
    for entry in names:
        if row := shared.get(entry):
            named.update((row["server"], *row["entries"]))
    return frozenset(named)


def clear_stale(
    state_root: Path,
    run: list[ServerSpec],
    state: dict[str, dict[str, Any]],
    entries: set[str],
    live: set[str],
    *,
    infer: bool = True,
) -> None:
    """Remove the saved state no server may read again. Blocking.

    Stale is the state of an entry of a group (it is from before the entry joined)
    and of a group's server that no entries form now. *entries* are the configured
    entry names: one that happens to read like a group's name is never taken for one.

    A stale server that still runs (*live*: the step that called this stops it next)
    would write its state again as it stops, so it is only marked (:data:`MARKS`),
    and removed by the first later call that finds it stopped: before that name is
    started again, in this process or the next. With *infer* false, confirmed
    group members and existing marks are still processed; only the orphan sweep
    waits until membership and references are read whole and no group is refused
    or unformed.
    """
    stale = {name for name, row in state.items() if not row["refused"]}
    if infer:
        current = {s.name for s in run} | {row["server"] for row in state.values()} | entries
        for folder in ("servers", "keys", "cursors", "queues"):
            try:
                found = [p.name.removesuffix(".json") for p in (state_root / folder).iterdir()]
            except OSError:
                continue
            stale.update(n for n in found if _GROUP_NAME.fullmatch(n) and n not in current)
    marks = state_root / MARKS
    try:
        stale.update(p.name for p in marks.iterdir() if valid_name(p.name))
    except OSError:
        pass
    for name in sorted(stale):
        try:
            if name in live:
                ensure_directory(marks)
                # Not followed through a link: an agent can plant one in the data home.
                flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                os.close(os.open(marks / name, flags, 0o600))
            else:
                _drop(state_root, name)
                (marks / name).unlink(missing_ok=True)
        except OSError as exc:
            # Left behind, the server would read marks from before the change and
            # answer old messages again; the start still goes on.
            logger.warning("channel host: old state of %r not removed (%s)", name, exc)


def _drop(state_root: Path, name: str) -> None:
    """Remove server *name*'s saved state: inbox, keys, cursors, queue."""
    from kiro_crew.channel_host.host import cursor_file, queue_file, server_dir

    folder = server_dir(state_root, name)
    # The server's log stays: it holds no mark, and says what ran before.
    inside = (
        [p for p in folder.iterdir() if p.name != LOG_NAME]
        if folder.is_dir() and not folder.is_symlink()
        else []
    )
    # Remove the cursor first: a new inbox beside an old cursor skips new messages.
    for path in (
        cursor_file(state_root, name),
        queue_file(state_root, name),
        *inside,
        state_root / "keys" / name,
    ):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
