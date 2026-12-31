"""When an app's agent specs are copied, restored from a copy, and when the copies end.

The files themselves are :mod:`kiro_crew.apps.agent_copies`. Everything here runs under the
agents lock or takes it (``bridges_agents._owned_agents_dir``).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

from kiro_crew.apps import agent_copies
from kiro_crew.apps.bridges_agents import (
    _TEMPLATE_RECORD_SUFFIX,
    _owned_agents_dir,
    _read_agent_config,
    _user_owned_agent_keys,
)
from kiro_crew.apps.bridges_sources import _kiro_agents_dir, _safe_link_name

logger = logging.getLogger("kiro_crew.apps.bridges")


def _other_source(copy: agent_copies.AgentCopy, source: str) -> bool:
    """Whether *copy* names another source than *source*. An unnamed one is no other."""
    copied_from = (copy.record or {}).get(agent_copies.SOURCE_KEY)
    return bool(source and copied_from) and copied_from != source


def _agent_copy_for(app_name: str, spec: Path, source: str) -> agent_copies.AgentCopy | None:
    """The usable copy of *spec* made for this install of *app_name*, if there is one.

    *source* is the note of where the app comes from now (``agent_copies.source_note``).
    """
    try:
        copy = agent_copies.read_copy(agent_copies.copy_path(spec))
        if copy is None or copy.spec is None or not copy.install or _other_source(copy, source):
            return None
        return copy if copy.install == agent_copies.install_id(app_name) else None
    except Exception as exc:  # noqa: BLE001 - an extra read never stops the registration
        logger.warning("The copy of agent file %s cannot be read: %s", spec.name, exc)
        return None


def _copy_decides(
    copy: agent_copies.AgentCopy, current: dict[str, Any] | None, record: dict[str, Any] | None
) -> bool:
    """Whether the owner's edits are to be taken from *copy*: not when the file in use,
    *current*, holds other edits."""

    def edits(spec: dict[str, Any] | None, written: dict[str, Any] | None) -> dict[str, Any]:
        return {key: (spec or {})[key] for key in _user_owned_agent_keys(spec, written)}

    try:
        mine = edits(current, record)
        return not mine or mine == edits(copy.spec, copy.record)
    except Exception:  # noqa: BLE001 - such as JSON nested too deep to compare
        logger.warning("The copy %s cannot be compared", copy.path, exc_info=True)
        return False


def _finish_agent_copy(
    app_name: str,
    spec: Path,
    copied: agent_copies.AgentCopy | None,
    *,
    used: bool,
    source: str,
) -> None:
    """Remove the copy whose edits *spec* now holds, or put aside one it could not take."""
    path = agent_copies.copy_path(spec)
    if not os.path.lexists(path):
        return
    try:
        if used:
            path.unlink()
            return
        if copied is None:
            # Not used because it, or what says which install this is, did not read a
            # moment ago: the next registration can still take it.
            read = agent_copies.read_copy(path)
            now = agent_copies.install_id(app_name)
            waits = read and read.spec is not None and read.install and now in ("", read.install)
            if read and waits and not _other_source(read, source):
                return
    except OSError as exc:
        logger.warning("The copy %s stays for the next registration: %s", path, exc)
        return
    except Exception as exc:  # noqa: BLE001 - not a copy this version can read
        logger.warning("The copy %s cannot be used: %s", path, exc)
    try:
        agent_copies.put_aside(path, spec.name)
    except Exception as exc:  # noqa: BLE001 - the registration goes on
        logger.warning("Could not put the copy %s aside: %s", path, exc)


def _install_or_blank(app_name: str) -> str:
    try:
        return agent_copies.install_id(app_name)
    except Exception:  # noqa: BLE001 - the copy is then kept, and used by no install
        logger.warning("Which install of %s this is cannot be read", app_name, exc_info=True)
        return ""


def _copy_agents(app_name: str, specs: Iterable[Path], *, removing: bool = True) -> None:
    """Copy *specs*. Never raises: what follows it runs whether or not a copy was made."""
    install = _install_or_blank(app_name)
    for spec in specs:
        try:
            record = _read_agent_config(spec.with_suffix(_TEMPLATE_RECORD_SUFFIX))
        except Exception as exc:  # noqa: BLE001 - such as JSON nested too deep
            logger.warning("The template record of %s cannot be read: %s", spec.name, exc)
            record = None
        agent_copies.save(spec, record, install=install, removing=removing)


def keep_agent_edits_over_repair(app_name: str, *, earlier_install: str, source: str) -> None:
    """Copy the agent specs of an app whose unreadable record an install just replaced.

    The install leaves the app off, so its specs are removed next, and the owner's edits
    would go with a record they came to repair. A copy *earlier_install* made joins the
    new install. Edits made to an app that came from elsewhere than *source*, or nobody can
    say from where, are not this app's: they are put aside.
    """
    prefix = _safe_link_name(app_name + "/")
    agents_dir = _kiro_agents_dir()
    if not agents_dir.is_dir():
        return
    now = agent_copies.source_note(source)

    def same_source(record: Mapping[str, Any] | None) -> bool:
        return bool(now) and (record or {}).get(agent_copies.SOURCE_KEY) == now

    def mine(suffix: str = "") -> list[Path]:
        return [
            e for e in agents_dir.iterdir() if e.name.startswith(prefix) and e.name.endswith(suffix)
        ]

    with _owned_agents_dir(agents_dir, lambda: bool(mine())) as owned:
        if not owned:
            return
        install = agent_copies.install_id(app_name)
        for path in mine(agent_copies.COPY_SUFFIX):
            try:
                copy = agent_copies.read_copy(path)
                if copy is None or not earlier_install or copy.install != earlier_install:
                    continue
                if same_source(copy.record):
                    agent_copies.move_to_install(copy, install=install)
                else:
                    agent_copies.put_aside(path, path.with_suffix(".json").name)
            except Exception as exc:  # noqa: BLE001 - the specs below are still copied
                logger.warning("The agent copy %s stays with its earlier install: %s", path, exc)
        for spec in mine(".json"):
            try:
                record = _read_agent_config(spec.with_suffix(_TEMPLATE_RECORD_SUFFIX))
                if same_source(record):
                    _copy_agents(app_name, [spec], removing=False)
                elif _user_owned_agent_keys(_read_agent_config(spec), record):
                    # For no install, so no registration takes it even before it is put aside.
                    agent_copies.save(spec, record, install="", removing=False)
                    path = agent_copies.copy_path(spec)
                    if os.path.lexists(path):
                        agent_copies.put_aside(path, spec.name)
            except Exception as exc:  # noqa: BLE001 - the other specs are still copied
                logger.warning("Agent file %s was not copied: %s", spec.name, exc)


def discard_agent_copies(app_name: str) -> list[str]:
    """Remove every copy of *app_name*'s agent specs. Returns those that could not go."""
    prefix = _safe_link_name(app_name + "/")
    agents_dir = _kiro_agents_dir()

    def copies() -> list[Path]:
        if not agents_dir.is_dir():
            return []
        return agent_copies.copies_of(agents_dir.iterdir(), prefix)

    try:
        with _owned_agents_dir(agents_dir, lambda: bool(copies())) as owned:
            for path in copies() if owned else ():
                try:
                    path.unlink()
                except OSError as exc:
                    logger.warning("Could not remove the agent copy %s: %s", path, exc)
            return [str(path) for path in copies()] if owned else []
    except Exception as exc:  # noqa: BLE001 - never fails the revoke or uninstall it follows
        logger.warning("Could not remove the agent copies of %s: %s", app_name, exc)
        return [f"{agents_dir / prefix}*{agent_copies.COPY_SUFFIX}"]
