"""Which chats get the two worker tools a conductor's specialist needs to report.

A conductor can dispatch any agent, but only an agent whose own spec mounts
``kirocrew-work`` can call ``work_brief`` and ``work_report``
(``acp.default_crew_servers.DEFAULT_CREW_SERVERS`` leaves that server off every
custom agent). With ``work_ledger.mount_worker_tools`` on, Kiro Crew mounts the
server for one session only, narrowed to those two tools
(docs/request-for-change/rfc-dispatched-agent-worker-tools.md).

This module holds the state every site shares, and reads nothing of the ACP layer:

* :func:`enabled` -- the setting, read on every call, failing closed. Only the
  mount sites read it; nothing that judges a running session does.
* :func:`note_conductor_created` / :func:`conductor_created` -- the in-memory
  stamp ``session_control.create_session`` sets when the creator held a ledger,
  before the eager spawn (RFC §5.1, rule 2).
* :func:`selected` -- rule 1 (bound) or rule 2 (stamped), for a session that is
  neither a Bot's thread nor a channel session. Asked by the mount sites only.
* :func:`record_mount` / :func:`forget_mount` / :func:`mounted_tools` -- what the
  session's CURRENT start actually received, written by the mount site that
  composed it (:mod:`kiro_crew.acp.worker_tools_mount`) from the spec that start
  consumed. The tool policy (:func:`with_worker_tools_include`), the ledger
  routes and the ``[WORK ITEM]`` note read this record and nothing else, so they
  cannot disagree with the mount about which spec file or setting applied.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict

logger = logging.getLogger(__name__)

#: The server mounted, and the most it lists and runs in such a session.
WORK_SERVER = "kirocrew-work"
WORKER_TOOLS: frozenset[str] = frozenset({"work_brief", "work_report"})

#: Stamps remembered. In memory, oldest evicted: a stamp past the bound keeps the
#: tools only once the session is bound (rule 1).
_KEPT = 4096
_lock = threading.Lock()
_stamps: OrderedDict[str, None] = OrderedDict()
#: Mount records, never evicted: an evicted record would lift a running worker's
#: narrowing and refusal. Each session's next start replaces its own record.
#: shortcut: not dropped when a session closes; one small entry per session that
#: ever mounted, until the process restarts. Drop it on close if that grows.
_mounts: dict[str, frozenset[str]] = {}

#: The opener of the context note (``context_blocks`` books it as ``work_item``).
WORK_ITEM_HEADER = "[WORK ITEM]"

_NOTE_BRIEF = (
    "Call `work_brief` first: the title and acceptance it returns are your definition " "of done. "
)
_NOTE_REPORT = (
    "Report with `work_report` at each real milestone (`progress`), when something "
    "outside the conductor stops you (`blocked`), when you need the conductor's "
    "decision (`question`), and when the acceptance is met (`done`, with the evidence "
    "in `artifacts`). Report before you stop: a turn that ends without a report wakes "
    "nobody. "
)


def worker_tool_refs(tools: frozenset[str] = WORKER_TOOLS) -> tuple[str, ...]:
    """The ``@kirocrew-work/<tool>`` refs (and KAS grants) for *tools*, sorted."""
    return tuple(f"@{WORK_SERVER}/{t}" for t in sorted(tools))


def enabled() -> bool:
    """Whether ``work_ledger.mount_worker_tools`` is on. Blocking: it may read config.

    Fails closed: a config that cannot be loaded reads as off.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        return KiroCrewConfig.load().work_ledger.mount_worker_tools is True
    except Exception:
        logger.debug("mount_worker_tools: config unreadable; treating as off", exc_info=True)
        return False


def _key(session_key: str | None) -> str:
    from kiro_crew.session_ledger_layout import ledger_key

    return ledger_key(session_key or "")


def _remember(store: OrderedDict, key: str, value: object) -> None:
    store[key] = value
    store.move_to_end(key)
    while len(store) > _KEPT:
        store.popitem(last=False)


def note_conductor_created(session_key: str) -> None:
    """Stamp *session_key* as created by a session that held a work ledger."""
    key = _key(session_key)
    if key:
        with _lock:
            _remember(_stamps, key, None)


def conductor_created(session_key: str | None) -> bool:
    """Whether *session_key* carries the :func:`note_conductor_created` stamp."""
    key = _key(session_key)
    with _lock:
        return bool(key) and key in _stamps


async def creator_holds_ledger(caller_session_key: str) -> bool:
    """Whether a create by *caller_session_key* should stamp its child (rule 2).

    False while the setting is off, so an install that never turns it on reads no
    ledger here. Both reads run off the event loop.
    """
    import asyncio

    if not await asyncio.to_thread(enabled):
        return False
    # circular import: the handlers package imports session control, which imports this.
    from kiro_crew.dashboard.handlers.work_ledger import holds_ledger

    return await holds_ledger(_key(caller_session_key))


def _excluded_session(session_key: str) -> bool:
    """A Bot's thread (its installer mounts the server) or a channel session."""
    from kiro_crew.members import is_member_session_key
    from kiro_crew.messaging.link import is_channel_session_key

    return is_member_session_key(session_key) or is_channel_session_key(session_key)


def _bound(session_key: str) -> bool:
    """Whether *session_key* is a bound worker, failing closed on an unreadable binding."""
    # circular import: the handlers package imports session control, which imports this.
    from kiro_crew.dashboard.handlers.work_ledger import session_is_bound_worker

    try:
        return session_is_bound_worker(session_key)
    except OSError:
        logger.debug("mount_worker_tools: binding unreadable for %s", session_key, exc_info=True)
        return False


def selected(session_key: str | None) -> bool:
    """Whether a start of *session_key* may mount the worker tools: the setting is on
    and the session is bound (rule 1) or a ledger holder created it (rule 2).

    A Bot's thread and a channel session never are. Blocking. For the mount sites
    only: a running session is judged by :func:`mounted_tools`.
    """
    if not session_key or _excluded_session(session_key):
        return False
    if not enabled():
        return False
    return conductor_created(session_key) or _bound(session_key)


def record_mount(session_key: str, tools: frozenset[str]) -> None:
    """Record that *session_key*'s current start received ``kirocrew-work`` with *tools*."""
    key = _key(session_key)
    granted = frozenset(tools) & WORKER_TOOLS
    if key and granted:
        with _lock:
            _mounts[key] = granted


def forget_mount(session_key: str | None) -> None:
    """Record that *session_key*'s current start received no injected ``kirocrew-work``."""
    key = _key(session_key)
    if key:
        with _lock:
            _mounts.pop(key, None)


def mounted_tools(session_key: str | None) -> frozenset[str] | None:
    """The worker tools *session_key*'s current start received, or ``None`` when it
    holds no injected mount (its spec's own entry, or none at all)."""
    key = _key(session_key)
    with _lock:
        return _mounts.get(key) if key else None


def with_worker_tools_include(policy: dict | None, session_key: str) -> dict | None:
    """*policy*, a session tool-policy answer, narrowed for an injected session.

    The ``include`` entry for ``kirocrew-work`` names only the tools the session's
    mount received, intersected with any narrower entry the agent's own policy
    already answers, so the shared dispatcher lists and runs nothing else from
    that server on any harness. Unchanged (``None`` included) for every other
    session.
    """
    tools = mounted_tools(session_key)
    if tools is None:
        return policy
    out = dict(policy or {})
    include = dict(out.get("include") or {})
    authored = include.get(WORK_SERVER)
    if isinstance(authored, list):
        tools = tools & frozenset(t for t in authored if isinstance(t, str))
    include[WORK_SERVER] = sorted(tools)
    out["include"] = include
    return out


def work_item_note(session_key: str | None) -> str:
    """The ``[WORK ITEM]`` note for a session that holds the injected mount and is
    bound, else ``""``; it asks only for the tools the mount granted. Blocking: it
    reads the binding."""
    tools = mounted_tools(session_key)
    if not tools or not session_key or not _bound(session_key):
        return ""
    names = " and ".join(f"`{t}`" for t in sorted(tools))
    body = (_NOTE_BRIEF if "work_brief" in tools else "") + (
        _NOTE_REPORT if "work_report" in tools else ""
    )
    return (
        f"{WORK_ITEM_HEADER}\nA conductor bound this chat to one work item, and Kiro Crew "
        f"gave it {names} for it. {body.rstrip()}\n[End of work item]\n"
    )


def reset_for_tests() -> None:
    """Forget every stamp and mount record (the per-test guard's reset)."""
    with _lock:
        _stamps.clear()
        _mounts.clear()


_reset_for_tests = reset_for_tests
