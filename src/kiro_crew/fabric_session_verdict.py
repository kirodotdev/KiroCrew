"""The facts the runtime fabric reads about one session's placement, and three answers.

Fabric-only: with the ``runtime_fabric`` switch off nothing imports it. The HTTP front's
session setup asks :func:`http_replace_scope`; the others have no caller yet. An answer
decides only from the facts here; the checks a caller already makes stay with it
(``chat_sharing_ineligible_reason``, ``session_idle_clock.hibernate_limit``,
``fabric_runtime_session_setup.session_confined``), and every one of them must agree.

The answers:

* :func:`join_refusal` (:func:`may_join_shared_engine` is the boolean over it): why the
  session keeps an engine of its own.
* :func:`http_replace_scope`: which MCP entries the HTTP front may replace.
* :func:`may_hibernate_early`: whether an idle session may leave before the ordinary
  idle timeout.

Facts describe the session, never a person: every caller of the gateway shares one pool.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Final, Literal


class Tri(enum.Enum):
    """A fact that is read and may be unreadable. An unset fact is ``None``, not UNKNOWN."""

    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


HttpScope = Literal["all", "control_plane", "none"]


@dataclass(frozen=True)
class SessionFacts:
    """One session's facts for one placement; a new placement reads them again.

    Each slot has one owner, the only code that fills it and the only rule that acts on
    it. ``None`` is a slot its owner does not fill: no answer changes on it.

    * ``bound_work_dir``: the session runs in a folder of its own
      (``session_mounts.confined``).
    * ``remote_workspace``: the placement is in a session environment, as the start
      passes it to ``resolve_chat_share``.
    * ``masks``: whether the edition hides or seals any directory for the session
      (``platform.interfaces.SessionMasks``, both lists). UNKNOWN: unreadable.
      Owner: the share placement; decides joining.
    * ``registry_declared``: whether the host declares an MCP registry. Owner: the
      HTTP front's session setup; decides the HTTP scope.
    * ``org_rule_start``: the organization's sandbox rule the placement starts from, one
      of ``mcp_gateway.http_rule.VERDICTS`` (``http_rule.start_rule``, kept per chat
      across a hibernation). Owner: the same setup; decides the HTTP scope.
    * ``resumable``: whether a later ``session/load`` can bring the session back
      (``session_parts.policy``). Owner: the idle sweep; decides early hibernation.
    * ``engine_native``: whether the engine starts MCP servers of its own for the
      session, outside Crew's session scope. UNKNOWN: unreadable. Owner: the share
      placement; decides joining.
    """

    bound_work_dir: bool = False
    remote_workspace: bool = False
    masks: Tri | None = None
    registry_declared: bool | None = None
    org_rule_start: str | None = None
    resumable: bool | None = None
    engine_native: Tri | None = None


@dataclass(frozen=True)
class RefusalRow:
    """One code a start's join refusal can carry; ``main_twin`` is main's code for the
    same refusal, ``None`` for one only the fabric gives."""

    code: str
    main_twin: str | None


#: Every join refusal code the package gives. ``test_fabric_session_verdict.py`` reads
#: the codes from the source and fails on one missing here, so a new code joins this
#: table, and ``metrics.chat_runtime_share.REFUSAL_REASONS``, in the same change.
JOIN_REFUSALS: Final[tuple[RefusalRow, ...]] = (
    RefusalRow("sharing_disabled", "sharing_disabled"),
    RefusalRow("backend_not_chat_shareable", "backend_not_chat_shareable"),
    RefusalRow("harness_switched_off", "harness_switched_off"),
    RefusalRow("kas_engine_not_shareable", "kas_engine_not_shareable"),
    RefusalRow("mcp_registry_governed", "mcp_registry_governed"),
    RefusalRow("session_environment", "session_environment"),
    RefusalRow("session_workspace", "session_workspace"),
    RefusalRow("memory_mode_not_shareable", "memory_mode_not_shareable"),
    RefusalRow("origin_not_dashboard", "origin_not_dashboard"),
    RefusalRow("member_session", "member_session"),
    RefusalRow("auto_permission_mode", "auto_permission_mode"),
    RefusalRow("native_subagents", "native_subagents"),
)


def facts_at_placement(session_key: str | None, *, remote_workspace: bool) -> SessionFacts:
    """The facts of *session_key*'s placement that have a reader today."""
    from kiro_crew import session_mounts

    return SessionFacts(
        bound_work_dir=session_mounts.confined(session_key),
        remote_workspace=remote_workspace,
    )


def join_refusal(facts: SessionFacts) -> str:
    """The :data:`JOIN_REFUSALS` code that keeps the session on its own engine, or ``""``.

    The two refusals main has too, in the order ``chat_sharing_ineligible_reason`` asks.
    """
    if facts.remote_workspace:
        return "session_environment"
    if facts.bound_work_dir:
        return "session_workspace"
    return ""


def may_join_shared_engine(facts: SessionFacts) -> bool:
    """Whether no fact here keeps the session off a shared engine."""
    return not join_refusal(facts)


def http_replace_scope(facts: SessionFacts) -> HttpScope:
    """Which MCP entries the HTTP front may replace: ``"all"``, only Kiro Crew's own
    (``"control_plane"``), or ``"none"``.

    Under a declared MCP registry the engine drops every entry that is not a registry
    pointer, and only a stdio entry can carry the mark, so nothing is replaced. A session
    whose other servers were handed back to the engine keeps them as main's entries.
    """
    from kiro_crew.mcp_gateway.http_rule import HAND_BACK

    if facts.registry_declared:
        return "none"
    return "control_plane" if facts.org_rule_start == HAND_BACK else "all"


def may_hibernate_early(facts: SessionFacts) -> bool:
    """Whether no fact here holds an idle session to the ordinary idle timeout.

    A remote workspace does, as ``session_hibernate.workspace_hold`` does: ending the
    runtime stops the commands still running there.
    """
    return not facts.remote_workspace
