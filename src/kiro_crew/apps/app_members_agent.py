"""A Bot an app makes on one of its own agents: that agent's abilities on the Bot's file.

``ctx.members.create(name, agent=...)`` (App Kit level 63). The Bot is made as every Bot
is (``app_members_sdk._create_blocking``): its own file, the conductor and its worker. Its
*agent* is then given to it the one way a person gives a Bot another agent's abilities,
the Bot editor's **Add abilities** (``mate_worker_kit``, whose recorded owner decision has
a Bot's worker carry its template's policy): the agent's servers, skills, resources and
directions join the Bot's own file, its limits join the file's switch-offs, and its hooks,
permissions and tool settings are layered on exactly, refused by name when the worker
cannot keep one or its harness applies none of them. So the Bot stays on its own file,
which the startup crewmate move (``mate_config_migration``) has nothing to move for, and
the agent's rules reach only the Bot's worker.

Two things narrow the editor's add for an app:

* *agent* must be one of the app's own agents, the file the app bridge wrote for it
  (``agent_turn_sdk._is_own_agent``, the rule ``ctx.turns`` holds a turn's agent to). A
  person's agent, another app's, Kiro Crew's own and a name no file declares are refused.
* The add may not let any tool run without a prompt that ran with one before
  (``preview``'s ``runs_unasked``). A person adding abilities is shown that and decides;
  no person sees an app's add, so it is refused instead, and so is every choice the
  editor leaves to the owner (``without_write_fallback`` is never sent).

Blocking file I/O; the SDK runs it off the event loop.
"""

from __future__ import annotations

from typing import Any

#: The Add-abilities refusal code for an add that would let a tool run unasked.
RUNS_UNASKED = "runs_unasked"


class AgentAbilitiesRefused(Exception):
    """The agent's abilities cannot be given to the Bot; ``code`` says why.

    A worker-kit code (``template_restrictions_uncarried``,
    ``template_policy_backend_unsupported``, ``template_unreadable`` ...) or
    :data:`RUNS_UNASKED`; ``detail`` names the field or rule, ``""`` when the code says it
    all.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def is_own_agent(app_name: str, agent: object) -> bool:
    """Whether *agent* names one of *app_name*'s own agents. Blocking; fails closed.

    An agent name is the ``name`` its spec declares (``<app>-scout``), never padded: the
    app bridge writes that file as ``<app>--<name>.json`` in the user agents folder, and a
    session of the name loads it only when the resolver finds that very file.
    """
    from kiro_crew.apps.agent_turn_sdk import _is_own_agent

    if not isinstance(agent, str) or not agent or agent != agent.strip():
        return False
    return _is_own_agent(app_name, agent)


def add_agent_abilities(app_name: str, member: str, agent: str) -> tuple[dict, dict]:
    """Add *agent*'s abilities to Bot *member*'s own file, as Add abilities adds them.

    The ``(result, routed)`` pair ``agent_capabilities.save_and_refresh_overlays`` takes:
    the worker kit's view of the Bot after the add, and the gateway-routed servers the add
    copied, so the overlay refresh can publish their stubs. Ownership is asked again here,
    in the same thread that reads the agent, before the preview reads it. The preview's
    revision binds the apply to the file and the result it judged, so an agent changed
    in between asks for a fresh preview (``stale_revision``) and is refused. The Security
    Event Log row names the app. Raises :class:`AgentAbilitiesRefused`.
    """
    from kiro_crew import mate_worker_kit
    from kiro_crew.dashboard.handlers.agent_capabilities import routed_entries
    from kiro_crew.mate_worker_kit import WorkerKitError

    if not is_own_agent(app_name, agent):
        raise AgentAbilitiesRefused("not_own_agent")
    body: dict[str, Any] = {"template": agent}
    try:
        plan = mate_worker_kit.preview(member, body)
        if plan.get("runs_unasked"):
            raise AgentAbilitiesRefused(RUNS_UNASKED)
        view, _policy_changed, added = mate_worker_kit.apply_reporting(
            member,
            {**body, "revision": plan["revision"]},
            caller=f"app:{app_name}",
            source="app_context",
        )
    except WorkerKitError as exc:
        raise AgentAbilitiesRefused(exc.code, exc.detail) from exc
    return view, routed_entries(added)


__all__ = ["RUNS_UNASKED", "AgentAbilitiesRefused", "add_agent_abilities", "is_own_agent"]
