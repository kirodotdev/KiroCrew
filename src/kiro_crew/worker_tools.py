"""Which chats get the two worker tools a conductor's specialist needs to report.

A conductor can dispatch any agent, but only an agent whose own spec mounts
``kirocrew-work`` can call ``work_brief`` and ``work_report``
(``acp.default_crew_servers.DEFAULT_CREW_SERVERS`` leaves that server off every
custom agent). With ``work_ledger.mount_worker_tools`` on, Kiro Crew mounts the
server for one session only, narrowed to those two tools
(docs/request-for-change/rfc-dispatched-agent-worker-tools.md).

This module answers the policy questions every mount site asks the same way:

* :func:`enabled` -- the setting, read on every call, failing closed.
* :func:`note_conductor_created` / :func:`creator_holds_ledger` -- the in-memory
  stamp ``session_control.create_session`` sets when the creator held a ledger,
  before the eager spawn (RFC §5.1, rule 2). Not persisted: after a restart the
  binding (rule 1) covers a session that was bound by then.
* :func:`selected` -- rule 1 or rule 2, for a session that is neither a Bot's
  thread nor a channel session.
* :func:`spec_lacks_work_server` -- the agent's own spec does not declare the
  server in any shape. A spec that does keeps its own entry, grants and tools.
* :func:`injected` -- all of the above: this session holds the injected mount.
  The tool-policy route narrows it to :data:`WORKER_TOOLS`, the ledger routes
  refuse it every conductor verb, and context assembly tells it to report.

The mounting itself lives in :mod:`kiro_crew.acp.worker_tools_mount`.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any

logger = logging.getLogger(__name__)

#: The server mounted, and the only tools it lists and runs in such a session.
WORK_SERVER = "kirocrew-work"
WORKER_TOOLS: tuple[str, ...] = ("work_brief", "work_report")
#: The KAS ``tools`` refs and ``allowedTools`` grants for :data:`WORKER_TOOLS`,
#: the same grant every ``kirocrew-worker`` holds (``agent._WORKER_WORK_GRANTS``).
WORKER_TOOL_REFS: tuple[str, ...] = tuple(f"@{WORK_SERVER}/{t}" for t in WORKER_TOOLS)

#: Conductor-created sessions remembered. In memory, oldest evicted: a session
#: past the bound keeps the tools only once it is bound (rule 1).
_STAMPS_KEPT = 4096
_stamps: OrderedDict[str, None] = OrderedDict()
_stamps_lock = threading.Lock()

#: The opener of the context note (``context_blocks`` books it as ``work_item``).
WORK_ITEM_HEADER = "[WORK ITEM]"

_WORK_ITEM_NOTE = (
    f"{WORK_ITEM_HEADER}\n"
    "A conductor bound this chat to one work item, and Kiro Crew gave it two tools "
    "for it: `work_brief` and `work_report`. Call `work_brief` first: the title and "
    "acceptance it returns are your definition of done. Report with `work_report` at "
    "each real milestone (`progress`), when something outside the conductor stops "
    "you (`blocked`), when you need the conductor's decision (`question`), and when "
    "the acceptance is met (`done`, with the evidence in `artifacts`). Report before "
    "you stop: a turn that ends without a report wakes nobody.\n"
    "[End of work item]\n"
)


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


def note_conductor_created(session_key: str) -> None:
    """Stamp *session_key* as created by a session that held a work ledger."""
    key = _key(session_key)
    if not key:
        return
    with _stamps_lock:
        _stamps[key] = None
        _stamps.move_to_end(key)
        while len(_stamps) > _STAMPS_KEPT:
            _stamps.popitem(last=False)


def conductor_created(session_key: str | None) -> bool:
    """Whether *session_key* carries the :func:`note_conductor_created` stamp."""
    key = _key(session_key)
    with _stamps_lock:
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
    """Whether the session may get the worker tools: the setting is on and it is
    bound (rule 1) or a ledger holder created it (rule 2). Blocking.

    A Bot's thread and a channel session never are.
    """
    if not session_key or _excluded_session(session_key):
        return False
    if not enabled():
        return False
    return conductor_created(session_key) or _bound(session_key)


def spec_lacks_work_server(spec: Any) -> bool:
    """Whether *spec* declares no ``kirocrew-work`` entry in ``mcpServers``.

    Any declared entry counts, a muted one included: it is the author's, and the
    spec's own tools and grants stand. A spec that could not be read (``None``,
    or not a mapping) answers False, so nothing is mounted on a spec nobody read.
    """
    if not isinstance(spec, dict):
        return False
    servers = spec.get("mcpServers")
    return not (isinstance(servers, dict) and WORK_SERVER in servers)


def spec_withholds_work_server(spec: Any) -> bool:
    """Whether *spec* withholds ``kirocrew-work`` whole (``excludedTools``,
    ``managedToolPolicy.excludeServers``, a whole-server deny)."""
    from kiro_crew.acp.default_crew_servers import withheld_whole

    return bool(withheld_whole(spec, [WORK_SERVER]))


def read_spec(agent: str | None, work_dir: Any = None) -> dict[str, Any] | None:
    """The spec file *agent* runs, project scope first. Blocking."""
    from kiro_crew.member_mate_tools import _read_template

    if not agent:
        return None
    return _read_template(agent, "", work_dir or None)


def _spec_qualifies(spec: Any) -> bool:
    """*spec* declares no ``kirocrew-work``, does not withhold it, and grants tools."""
    if not spec_lacks_work_server(spec) or spec_withholds_work_server(spec):
        return False
    # An agent that declares no tools at all stays tool-less.
    return spec.get("tools") != []


def mounts_for(session_key: str | None, spec: Any) -> bool:
    """Whether a session of *spec* under *session_key* gets the injected mount.

    The switch-offs of the global settings file (``disabled``, ``disabledTools``)
    are asked by each mount site, beside its own array. Blocking.
    """
    return _spec_qualifies(spec) and selected(session_key)


def injected(session_key: str | None, agent: str | None, work_dir: Any = None) -> bool:
    """Whether *session_key*, running *agent*, holds the injected mount. Blocking."""
    return selected(session_key) and _spec_qualifies(read_spec(agent, work_dir))


def with_worker_tools_include(
    policy: dict[str, Any] | None, session_key: str, agent: str
) -> dict[str, Any] | None:
    """*policy*, a session tool-policy answer, narrowed for an injected session.

    The ``include`` entry for ``kirocrew-work`` names only :data:`WORKER_TOOLS`, so
    the shared dispatcher lists and runs nothing else from that server on any
    harness, those that mount a server whole included. Unchanged (``None``
    included) for every other session. Blocking.
    """
    if not injected(session_key, agent):
        return policy
    out = dict(policy or {})
    include = dict(out.get("include") or {})
    include[WORK_SERVER] = list(WORKER_TOOLS)
    out["include"] = include
    return out


def work_item_note(session_key: str | None, agent: str | None) -> str:
    """The ``[WORK ITEM]`` note for an injected session that is bound, else ``""``.

    Blocking: it reads the config, the binding and the spec.
    """
    if not session_key or not enabled() or not _bound(session_key):
        return ""
    return _WORK_ITEM_NOTE if injected(session_key, agent) else ""


def _reset_for_tests() -> None:
    with _stamps_lock:
        _stamps.clear()
