"""One cross-process authority over a sign-in key save: its ``config.json`` and ``.env`` halves.

A key save writes ``config.json`` first and ``.env`` second: the Settings routes
(``kas_api_key.py``, ``pod_sign_in.py``) in the gateway, and the terminal saves
(``kas_api_key_save.py``, ``cloud/pod_key_seam.py``) in a process of their own. Each file
has its own lock and the gateway's config lock is in-process only, so without this module a
terminal save and a dashboard removal could interleave and leave neither result.

* :func:`held` (and :func:`held_async` in the gateway) takes one exclusive lock in
  ``<data home>/run/`` for the whole save: its reads, both writes and any rollback.
* :func:`begin` records, before the config write, the values the save writes, what they
  held, and the ``.env`` names it sets or deletes; :func:`end` deletes the record once
  both halves agree. A record left behind means the saver died between the halves, and
  the next :func:`held` settles it: a removal is finished (deleting needs no secret), and
  a save whose key never reached ``.env`` has its settings put back, since the key itself
  is written nowhere but ``.env``.

The record holds setting values and ``.env`` names, never a key. ``run/`` is read-only to
a sandboxed process, and recovery touches only the settings and names below.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator, Iterator, Mapping

logger = logging.getLogger(__name__)

LOCK_LEAF = "key-save.lock"
INTENT_LEAF = "key-save-intent.json"
#: What a record may name: the settings and ``.env`` names the key saves write
#: (``kas_bundle``: an earlier build's save, cut before an update).
_SECTIONS = {
    "agent": frozenset({"kas_api_key_sign_in", "kas_api_key_first", "kas_bundle", "acp_backend"}),
    "pods": frozenset({"sign_in", "host_login_allowed"}),
}
_ENV_NAMES = frozenset({"KIRO_API_KEY", "POD_KIRO_API_KEY"})


class LockUnavailable(OSError):
    """The key-save lock could not be taken: another save held it past the wait."""


def _run_dir() -> Path:
    from kiro_crew.config.loader import config_dir

    return config_dir() / "run"


def _acquire() -> int:
    from kiro_crew import platform_compat

    run = _run_dir()
    try:
        run.mkdir(parents=True, exist_ok=True)
        fd = platform_compat.open_create_or_existing(str(run / LOCK_LEAF), os.O_RDWR, 0o600)
    except OSError as exc:
        raise LockUnavailable(str(exc)) from exc
    try:
        platform_compat.acquire_lock(fd, exclusive=True)
    except BaseException as exc:
        os.close(fd)
        if isinstance(exc, OSError):
            raise LockUnavailable(str(exc)) from exc
        raise
    try:
        recover()
    except Exception as exc:  # noqa: BLE001 - the record stays for the next save
        logger.warning("key save: could not settle an unfinished save (%s)", type(exc).__name__)
    return fd


def _release(fd: int) -> None:
    from kiro_crew import platform_compat

    try:
        platform_compat.release_lock(fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def held() -> Iterator[None]:
    """Hold the key-save lock, after settling a save an earlier holder left. Blocking."""
    fd = _acquire()
    try:
        yield
    finally:
        _release(fd)


@contextlib.asynccontextmanager
async def held_async() -> AsyncIterator[None]:
    """:func:`held` for a request handler; a cancelled wait still releases the lock."""
    task = asyncio.ensure_future(asyncio.to_thread(_acquire))
    try:
        fd = await asyncio.shield(task)
    except asyncio.CancelledError:
        [got] = await asyncio.gather(task, return_exceptions=True)
        if isinstance(got, int):
            _release(got)
        raise
    try:
        yield
    finally:
        _release(fd)


def begin(section: str, values: Mapping[str, Any], env: Mapping[str, str | None]) -> None:
    """Record the save about to write *values* in *section*, then *env*. Blocking.

    A save that writes one file only needs no record: each file's own write is atomic.
    """
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.config.loader import read_config_for_update

    if not values or not env:
        return
    held_now = read_config_for_update().get(section)
    if not isinstance(held_now, dict):
        held_now = {}
    record = {
        "section": section,
        "written": dict(values),
        "before": {name: held_now[name] for name in values if name in held_now},
        "set": sorted(name for name, value in env.items() if value is not None),
        "delete": sorted(name for name, value in env.items() if value is None),
    }
    atomic_write(_run_dir() / INTENT_LEAF, json.dumps(record), mode=0o600, fsync=True)


def end() -> None:
    """Delete the record :func:`begin` wrote. Blocking."""
    with contextlib.suppress(FileNotFoundError):
        os.unlink(_run_dir() / INTENT_LEAF)


def _valid(record: Any) -> bool:
    if not isinstance(record, dict) or record.get("section") not in _SECTIONS:
        return False
    names = _SECTIONS[record["section"]]
    written, before = record.get("written"), record.get("before")
    env = [*(record.get("set") or ()), *(record.get("delete") or ())]
    return (
        isinstance(written, dict)
        and isinstance(before, dict)
        and set(written) <= names
        and set(before) <= set(written)
        and bool(env)
        and set(env) <= _ENV_NAMES
    )


def recover() -> None:
    """Settle a save whose process died between its two writes. Caller holds the lock."""
    from kiro_crew.config.loader import read_config_for_update, read_env_file_credential
    from kiro_crew.config.loader_document import update_config_locked
    from kiro_crew.user_json import strict_json_equal

    path = _run_dir() / INTENT_LEAF
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        record = None
    if not _valid(record):
        logger.warning("key save: dropped an unreadable record of an unfinished save")
        end()
        return
    section, written, before = record["section"], record["written"], record["before"]
    current = read_config_for_update().get(section)
    ours = isinstance(current, dict) and all(
        name in current and strict_json_equal(current[name], value)
        for name, value in written.items()
    )
    if ours and record.get("delete") and not record.get("set"):
        # A removal: finish deleting what it set out to delete.
        from kiro_crew.dashboard.handlers.messaging import _write_env_updates

        _write_env_updates({name: None for name in record["delete"]})
    elif ours:
        definitive: list[bool] = []
        missing = [
            name
            for name in record["set"]
            if not read_env_file_credential(name, definitive=definitive).strip()
        ]
        if not all(definitive):
            raise OSError("the .env file could not be read")
        if missing:
            # A save whose key never landed: its settings go back, where still its own.
            def _mutate(doc: dict) -> dict:
                held_now = doc.get(section)
                if not isinstance(held_now, dict):
                    return doc
                for name, value in written.items():
                    if name in held_now and strict_json_equal(held_now[name], value):
                        if name in before:
                            held_now[name] = before[name]
                        else:
                            held_now.pop(name)
                return doc

            update_config_locked(mutate=_mutate)
    logger.info("key save: settled a save that did not finish")
    end()
