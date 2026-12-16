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
* The add may grant nothing: no approval the Bot's file did not hold (an
  ``allowedTools`` entry, a server's ``autoApprove``, a ``permissions`` allow, including
  one on a tool the worker already selects), no allow of a shape no approval names, no
  newly selected tool an approval reaches (the editor's ``runs_unasked``), and no tool
  setting that only grants (``mate_restriction_carry._GRANT_ONLY_SETTINGS``). A person
  adding abilities is shown each of those and decides; no person sees an app's add, so
  it is refused instead, and so is every choice the editor leaves to the owner
  (``without_write_fallback`` is never sent).

The add is judged and applied on one plan: the plan's own revision is what the apply
is bound to, so an agent or a file changed in between is refused as stale, never applied
unjudged. And it is made only on the Bot this create made, asked again by id and app
under the config lock the add holds.

Blocking file I/O; the SDK runs it off the event loop.
"""

from __future__ import annotations

from typing import Any

#: The refusal code for an add that would grant anything: let a tool run unasked.
RUNS_UNASKED = "runs_unasked"
#: The refusal code for a roster row that is not the Bot the create made.
MEMBER_CHANGED = "member_changed"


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


def _still_the_apps(app_name: str, member: str, member_id: str) -> bool:
    """Whether roster row *member* is still the Bot *member_id* of *app_name*. Blocking.

    A ``config.json`` that does not parse loads an empty roster, so it answers no.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        record = KiroCrewConfig.load().agents.get(member)
    except Exception:  # noqa: BLE001 - an unreadable roster names no Bot of the app's
        return False
    return (
        record is not None
        and getattr(record, "member_id", "") == member_id
        and getattr(record, "source", "") == app_name
    )


def _setting_grants(value: Any, held: Any) -> bool:
    """Whether grant-only tool setting *value* grants anything *held* did not.

    A list grants each item *held* does not list; any other value grants when it is
    set and differs from *held*. So a ``false``, an empty list and a setting the file
    already holds grant nothing.
    """
    if isinstance(value, list):
        had = held if isinstance(held, list) else []
        return any(item not in had for item in value)
    return bool(value) and value != held


def _grants_added(before: dict[str, Any], after: dict[str, Any], base: Any) -> list[str]:
    """What the add from Bot file *before* to *after* would grant, by name; ``[]`` for none.

    Every approval *after* holds that *before* did not (``mate_worker_kit._approval_refs``:
    ``allowedTools``, a server's ``autoApprove``, an ``mcp`` or built-in ``permissions``
    allow), whether or not the tool it names is newly selected; an allow of a shape no
    approval names; the editor's ``runs_unasked``; and every grant-only tool setting
    (``mate_restriction_carry._GRANT_ONLY_SETTINGS``) of *after* that grants more than
    *before*'s (:func:`_setting_grants`).
    """
    from kiro_crew import mate_worker_kit as kit
    from kiro_crew.mate_restriction_carry import _GRANT_ONLY_SETTINGS
    from kiro_crew.mate_spec_policy import policy_of

    found = sorted(kit._approval_refs(after, base) - kit._approval_refs(before, base))
    if kit._unlisted_allow_added(before, after) or kit._runs_unasked(before, after, base):
        found.append("permissions")

    def _settings(spec: dict[str, Any]) -> dict[str, Any]:
        value = policy_of(spec).get("toolsSettings")
        return value if isinstance(value, dict) else {}

    held = _settings(before)
    for tool, entry in sorted(_settings(after).items()):
        if not isinstance(entry, dict):
            continue
        old = held.get(tool)
        old_entry: dict[str, Any] = old if isinstance(old, dict) else {}
        found += [
            f"toolsSettings.{tool}.{key}"
            for key in sorted(_GRANT_ONLY_SETTINGS & set(entry))
            if _setting_grants(entry[key], old_entry.get(key))
        ]
    return found


def add_agent_abilities(
    app_name: str, member: str, member_id: str, agent: str
) -> tuple[dict, dict]:
    """Add *agent*'s abilities to Bot *member*'s own file, as Add abilities adds them.

    The ``(result, routed)`` pair ``agent_capabilities.save_and_refresh_overlays`` takes:
    the worker kit's view of the Bot after the add, and the gateway-routed servers the add
    copied, so the overlay refresh can publish their stubs. Runs under that call's config
    lock. Row *member* must still be the Bot *member_id* of the app's
    (:data:`MEMBER_CHANGED` otherwise), and ownership of *agent* is asked again here, in
    the thread that reads it. The add is planned once, judged on that plan
    (:func:`_grants_added`, :data:`RUNS_UNASKED`), and applied bound to that plan's
    revision, so an agent or file changed in between is refused (``stale_revision``).
    The Security Event Log row names the app. Raises :class:`AgentAbilitiesRefused`.
    """
    from kiro_crew import mate_worker_kit
    from kiro_crew.dashboard.handlers.agent_capabilities import routed_entries
    from kiro_crew.mate_worker_kit import WorkerKitError

    if not _still_the_apps(app_name, member, member_id):
        raise AgentAbilitiesRefused(MEMBER_CHANGED)
    if not is_own_agent(app_name, agent):
        raise AgentAbilitiesRefused("not_own_agent")
    body: dict[str, Any] = {"template": agent}
    try:
        _path, spec, new_spec, _template, _tkit = mate_worker_kit._plan(member, body)
        grants = _grants_added(spec, new_spec, mate_worker_kit._worker_base_or_none())
        if grants:
            raise AgentAbilitiesRefused(RUNS_UNASKED, ", ".join(grants))
        view, _policy_changed, added = mate_worker_kit.apply_reporting(
            member,
            {**body, "revision": mate_worker_kit._plan_revision(spec, new_spec)},
            caller=f"app:{app_name}",
            source="app_context",
        )
    except WorkerKitError as exc:
        raise AgentAbilitiesRefused(exc.code, exc.detail) from exc
    return view, routed_entries(added)


__all__ = [
    "MEMBER_CHANGED",
    "RUNS_UNASKED",
    "AgentAbilitiesRefused",
    "add_agent_abilities",
    "is_own_agent",
]
