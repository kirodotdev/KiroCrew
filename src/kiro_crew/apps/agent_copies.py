"""Copies of an app's agent specs, made before a failed read removes the specs.

Whether an app may run can depend on its ``installed.json`` or ``app.json``. When one of
them cannot be read, the app is refused and its agent specs go, as after any refusal. The
owner took nothing away then, so their edits are first copied to
``<agents dir>/<app>--<agent>.edits``. The next registration takes them from there.

This module only knows files. ``bridges_agents`` decides when, under the agents lock.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, read_bytes_with_retry, replace_with_retry
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

#: Not ``.json``, so neither kiro-cli nor a spec scan loads a copy as an agent.
COPY_SUFFIX = ".edits"

#: Key of the template record that holds the app's source (:func:`source_note`). No spec
#: has it, so it never takes part in telling the owner's edits apart.
SOURCE_KEY = "//source"

#: A copy, or one put aside because it could not be used (:func:`put_aside`).
_COPY_NAME_RE = re.compile(r".+\.edits(?:-\d+)?", re.DOTALL)

#: Tells the owner a title and a body. The gateway sets it; a CLI process only logs.
_tell_owner: Callable[[str, str], None] | None = None

#: What there was to tell before the gateway set it: the built-ins register earlier.
_untold: deque[tuple[str, str]] = deque(maxlen=20)


def set_owner_notifier(tell: Callable[[str, str], None] | None) -> None:
    """Set how the owner is told about a copy that could not be used. Any thread calls it.

    What waited for it is told now. None forgets both.
    """
    global _tell_owner
    _tell_owner = tell
    waiting = list(_untold)
    _untold.clear()
    if tell is not None:
        for title, body in waiting:
            _tell(title, body)


@dataclass(frozen=True)
class AgentCopy:
    """One copy. ``spec`` is None when the owner's file was not a JSON object."""

    path: Path
    text: str
    spec: dict[str, Any] | None
    record: dict[str, Any] | None
    install: str


def install_id(app_name: str) -> str:
    """Which install of *app_name* a copy belongs to, or ``""`` when nothing says.

    Derived from the app's gateway secret, which a store install renews and an update keeps.
    Hashed again, because a session can read the agents directory.
    """
    from kiro_crew.apps.crew_api_grant import install_of

    digest = install_of(app_name)
    return hashlib.sha256(f"agent-copy:{digest}".encode()).hexdigest()[:16] if digest else ""


def source_note(source: str) -> str:
    """*source* (a repository or folder) hashed, as it can hold a credential; ``""`` for none."""
    from kiro_crew.apps.registry_pipeline.git_targets import _normalize_git_target

    if not source.strip():
        return ""
    named = f"agent-source:{_normalize_git_target(source.strip())}"
    return hashlib.sha256(named.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def installed_source_note(app_name: str) -> str:
    """:func:`source_note` of the app as its record names it, or ``""`` when that is unread."""
    from kiro_crew.apps.manager import get_app

    try:
        info = get_app(app_name, grant_rows=False) or {}
        return source_note(str(info.get("sourceUrl") or info.get("source") or ""))
    except Exception:  # noqa: BLE001 - an extra read never stops the registration
        logger.debug("the source of %s could not be read", app_name, exc_info=True)
        return ""


def copy_path(spec: Path) -> Path:
    return spec.with_suffix(COPY_SUFFIX)


def owner_mode(path: Path) -> int:
    """The mode a write of *path* with no mode would give it, less its group and other bits.

    For a write of a spec's text, its template record or its copy: the spec can hold
    the ``env`` values of the owner's MCP servers, and the agents folder is outside
    the data home, where a write with no mode takes the umask's.
    """
    from kiro_crew.atomic_write import _get_default_mode
    from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE, is_owner_only_target

    given = OWNER_ONLY_FILE_MODE if is_owner_only_target(path) else _get_default_mode()
    return given & 0o600


def read_copy(path: Path) -> AgentCopy | None:
    """The copy at *path*, or None when there is none. Raises when it cannot be read."""
    try:
        data = json.loads(read_bytes_with_retry(path))
    except FileNotFoundError:
        return None
    text, record = data["spec"], data["record"]
    if not isinstance(record, dict):
        record = None
    try:
        text.encode("utf-8")  # bytes that are not UTF-8 are kept, but go into no new file
        spec = loads_user_json(text)
    except ValueError:
        spec = None
    return AgentCopy(
        path=path,
        text=text,
        spec=spec if isinstance(spec, dict) else None,
        record=record,
        install=data["install"],
    )


def _write(path: Path, *, text: str, record: Any, install: str) -> None:
    body = {"install": install, "record": record, "spec": text}
    atomic_write(path, json.dumps(body, indent=2) + "\n", mode=owner_mode(path))


def save(spec: Path, record: dict[str, Any] | None, *, install: str, removing: bool = True) -> None:
    """Copy *spec*, every byte of it. Never raises, so the caller always goes on.

    When no copy can be written (a full disk), the file itself is kept under a name nothing
    reads: renamed when it is being removed, else as a second link to it.
    """
    path = copy_path(spec)
    try:
        if not stat.S_ISREG(os.lstat(spec).st_mode):
            return  # a legacy link at the app's own template: nobody's edits
        text = read_bytes_with_retry(spec).decode("utf-8", "surrogateescape")
        try:
            earlier = read_copy(path)
        except Exception:  # noqa: BLE001 - put aside below, whatever it holds
            earlier = None
        if earlier and (earlier.text, earlier.install) == (text, install):
            return
        if os.path.lexists(path):
            put_aside(path, spec.name)
        _write(path, text=text, record=record, install=install)
        logger.info("Copied agent file %s to %s", spec.name, path.name)
        return
    except FileNotFoundError:
        if not os.path.lexists(spec):
            return
        logger.warning("Agent file %s could not be copied", spec, exc_info=True)
    except Exception:  # noqa: BLE001 - tried another way below
        logger.warning("Agent file %s could not be copied", spec, exc_info=True)
    try:
        kept = _free_name(path)
        if removing:
            replace_with_retry(spec, kept)
        else:
            os.link(spec, kept)
    except Exception as exc:  # noqa: BLE001 - the caller removes the file either way
        logger.error("Agent file %s could not be kept: %s", spec, exc)
        _tell(
            "Changes to an agent file could not be kept",
            f"Kiro Crew could not check the app of {spec.name}, and could not keep a copy "
            "of the file. Your changes to it may be gone.",
        )
        return
    _told_kept(kept, spec.name)


def move_to_install(copy: AgentCopy, *, install: str) -> None:
    """Give *copy* to a reinstall that repaired the same app's record."""
    _write(copy.path, text=copy.text, record=copy.record, install=install)


def put_aside(path: Path, spec_name: str) -> None:
    """Keep a copy that cannot be used under a name no registration reads; tell the owner once."""
    kept = _free_name(path)
    replace_with_retry(path, kept)
    _told_kept(kept, spec_name)


def _free_name(path: Path) -> Path:
    numbered = (path.with_name(f"{path.name}-{n}") for n in count(1))
    return next(p for p in numbered if not os.path.lexists(p))


def _told_kept(kept: Path, spec_name: str) -> None:
    logger.warning("An earlier version of agent file %s is kept as %s", spec_name, kept)
    _tell(
        "An earlier version of an agent file was kept",
        f"Kiro Crew kept {spec_name} while its app could not be checked, and could not "
        f"put your changes back into the file in use now. The earlier version is {kept}.",
    )


def _tell(title: str, body: str) -> None:
    if _tell_owner is None:
        _untold.append((title, body))
        return
    try:
        _tell_owner(title, body)
    except Exception:  # noqa: BLE001 - the log says the same
        logger.warning("The owner could not be told: %s", body, exc_info=True)


def copies_of(entries: Iterable[Path], prefix: str) -> list[Path]:
    """The copies among *entries* whose spec name starts with *prefix*, put aside ones too."""
    return [e for e in entries if e.name.startswith(prefix) and _COPY_NAME_RE.fullmatch(e.name)]
